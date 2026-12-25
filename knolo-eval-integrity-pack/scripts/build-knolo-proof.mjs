import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import {
  copyFile,
  cp,
  mkdir,
  mkdtemp,
  readFile,
  rm,
  writeFile,
} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const packRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const proofDir = path.join(packRoot, 'artifacts');
const tempRoot = await mkdtemp(path.join(os.tmpdir(), 'eval-evidence-knolo-'));
const publisher = path.join(tempRoot, 'publisher');
const receiver = path.join(tempRoot, 'receiver');
const publisherSkills = path.join(publisher, 'skills');
const managedSkills = path.join(publisher, 'managed-skills');
const exportDir = path.join(publisher, 'export');
const receiverImage = path.join(receiver, 'image');
const publisherConfig = path.join(publisher, 'box.config.json');
const receiverConfig = path.join(receiver, 'knolo-mcp.json');

function command(name, args, env, options = {}) {
  const result = spawnSync(name, args, {
    cwd: packRoot,
    env,
    encoding: 'utf8',
    maxBuffer: 20 * 1024 * 1024,
    ...options,
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(
      `${name} ${args.join(' ')} failed (exit ${result.status})\n${result.stdout}\n${result.stderr}`
    );
  }
  return result.stdout.trim();
}

function commandMustFail(name, args, env) {
  const result = spawnSync(name, args, {
    cwd: packRoot,
    env,
    encoding: 'utf8',
    maxBuffer: 20 * 1024 * 1024,
  });
  if (result.error) throw result.error;
  assert.notEqual(result.status, 0, `${name} unexpectedly accepted tampered bytes`);
  return result.stderr.trim();
}

function createMcpSession(configPath, env) {
  const child = spawn('knolo-mcp', ['--config', configPath], {
    cwd: packRoot,
    env,
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  let buffer = '';
  let stderr = '';
  const messages = new Map();
  const waiters = new Map();
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', (chunk) => {
    buffer += chunk;
    while (buffer.includes('\n')) {
      const index = buffer.indexOf('\n');
      const line = buffer.slice(0, index).trim();
      buffer = buffer.slice(index + 1);
      if (!line.startsWith('{')) continue;
      let message;
      try {
        message = JSON.parse(line);
      } catch {
        continue;
      }
      if (message.id === undefined) continue;
      messages.set(message.id, message);
      const waiter = waiters.get(message.id);
      if (waiter) {
        waiters.delete(message.id);
        waiter.resolve(message);
      }
    }
  });
  child.stderr.on('data', (chunk) => {
    stderr += chunk;
  });

  const rpc = (id, method, params = {}) => new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      waiters.delete(id);
      reject(new Error(`MCP request timed out: ${method}\n${stderr}`));
    }, 90000);
    waiters.set(id, {
      resolve: (message) => {
        clearTimeout(timer);
        resolve(message);
      },
    });
    child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id, method, params })}\n`);
  });

  return {
    child,
    rpc,
    notify: (method) => child.stdin.write(
      `${JSON.stringify({ jsonrpc: '2.0', method })}\n`
    ),
    stderr: () => stderr,
  };
}

async function main() {
  await mkdir(publisherSkills, { recursive: true });
  await mkdir(managedSkills, { recursive: true });
  await mkdir(receiverImage, { recursive: true });
  await mkdir(proofDir, { recursive: true });
  for (const name of [
    'skills.v5',
    'policy.json',
    'pins.json',
    'verification.json',
    ...[1, 2, 3].flatMap((index) => [
      `query-${index}.receipt.json`,
      `query-${index}.verify.json`,
      `query-${index}.cite.json`,
    ]),
  ]) {
    await rm(path.join(proofDir, name), { force: true });
  }
  await cp(path.join(packRoot, 'skills'), publisherSkills, { recursive: true });

  const publisherEnv = {
    ...process.env,
    HOME: publisher,
    KNOLO_BOX_SKILLS: publisherSkills,
    KNOLO_BOX_MANAGED_SKILLS: managedSkills,
  };
  const receiverEnv = { ...process.env, HOME: receiver };

  command('knolo-box', [
    'init', '--config', publisherConfig,
    '--skills', publisherSkills,
    '--managed-skills', managedSkills,
    '--agent', 'publisher',
    '--tolerant',
  ], publisherEnv);
  const buildOutput = command('knolo-box', ['build', '--config', publisherConfig], publisherEnv);
  const publisherBox = path.join(publisher, '.knolo', 'box');
  const pins = JSON.parse(await readFile(path.join(publisherBox, 'pins.json'), 'utf8'));
  const pin = pins.scopes?.skills;
  assert.ok(pin?.sha256, 'skills image pin is missing');
  assert.ok(pin?.stateRoot, 'skills image stateRoot is missing');
  assert.deepEqual(Object.keys(pins.scopes), ['skills'], 'only the skills scope may be published');

  const policy = JSON.parse(await readFile(path.join(publisherBox, 'policy.json'), 'utf8'));
  assert.equal(policy.default, 'deny');
  assert.ok(policy.rules.every((rule) => rule.principal === 'box:reader'));

  const sourceImage = path.join(publisherBox, 'skills.v5');
  command('knolo', ['verify', sourceImage], publisherEnv);
  command('knolo-box', [
    'export', '--config', publisherConfig,
    '--out', exportDir, '--license', 'Apache-2.0',
  ], publisherEnv);
  const exportedImage = path.join(exportDir, 'skills.v5');
  const exportedBytes = await readFile(exportedImage);
  const sourceBytes = await readFile(sourceImage);
  assert.deepEqual(exportedBytes, sourceBytes, 'exported image must preserve its pinned bytes');

  await copyFile(exportedImage, path.join(receiverImage, 'skills.v5'));
  await copyFile(path.join(publisherBox, 'policy.json'), path.join(receiverImage, 'policy.json'));
  command('knolo', ['verify', path.join(receiverImage, 'skills.v5')], receiverEnv);

  command('knolo', [
    'mount', 'add', `sha256:${pin.sha256}`,
    '--path', path.join(receiverImage, 'skills.v5'),
    '--policy', path.join(receiverImage, 'policy.json'),
    '--config', receiverConfig,
    '--id', 'skills',
    '--agent', 'receiver',
    '--audit-dir', path.join(receiver, 'audit'),
  ], receiverEnv);

  const session = createMcpSession(receiverConfig, receiverEnv);
  const searchProofs = [];
  try {
    const initialized = await session.rpc(1, 'initialize', {
      protocolVersion: '2025-11-25',
      capabilities: {},
      clientInfo: { name: 'eval-evidence-gate-verifier', version: '1.0.0' },
    });
    assert.equal(initialized.result?.protocolVersion, '2025-11-25');
    assert.equal(initialized.result?.serverInfo?.name, 'knolo');
    session.notify('notifications/initialized');

    const listed = await session.rpc(2, 'tools/list');
    const available = listed.result.tools.map((tool) => tool.name);
    for (const toolName of ['knolo_search', 'knolo_get', 'knolo_verify', 'knolo_status']) {
      assert.ok(available.includes(toolName), `missing MCP tool ${toolName}`);
    }

    const queries = [
      'predeclared canary exposure exact normalized variants',
      'attempted failed scored denominator',
      'blinded annotation rubric agreement',
    ];
    let requestId = 3;
    for (let index = 0; index < queries.length; index += 1) {
      const query = queries[index];
      const searched = await session.rpc(requestId, 'tools/call', {
        name: 'knolo_search',
        arguments: { query, imageIds: ['skills'] },
      });
      requestId += 1;
      assert.notEqual(searched.result?.isError, true, `search failed: ${query}`);
      const structured = searched.result?.structuredContent;
      assert.ok(structured?.hits?.length, `no Knolo hits for query: ${query}`);
      const hit = structured.hits[0];
      const receipt = structured.receipts?.[0];
      assert.ok(receipt?.receiptId?.startsWith('qr_'), 'query receipt id missing');

      const bundlePath = path.join(proofDir, `query-${index + 1}.receipt.json`);
      const verifyPath = path.join(proofDir, `query-${index + 1}.verify.json`);
      const citePath = path.join(proofDir, `query-${index + 1}.cite.json`);
      command('knolo', [
        'receipt', 'export', receipt.receiptId,
        '--config', receiverConfig,
        '--out', bundlePath,
        '--redact',
      ], receiverEnv);
      const verifyOutput = command('knolo', [
        'receipt', 'verify', bundlePath,
        '--pack', path.join(receiverImage, 'skills.v5'),
      ], receiverEnv);
      const citeOutput = command('knolo', [
        'receipt', 'cite', bundlePath,
        '--pack', path.join(receiverImage, 'skills.v5'),
        '--out', citePath,
      ], receiverEnv);

      await writeFile(verifyPath, `${verifyOutput}\n`, 'utf8');
      const verify = JSON.parse(verifyOutput);
      assert.equal(verify.ok, true);
      assert.equal(verify.integrity, 'record-and-replay');
      assert.equal(verify.decision, 'allow');
      const cite = JSON.parse(citeOutput);
      assert.equal(cite.version, 'knolo-verified-answer-v1');
      assert.equal(cite.pack.byteSha256, pin.sha256);
      assert.equal(cite.pack.stateRoot, pin.stateRoot);
      searchProofs.push({
        query,
        receiptId: receipt.receiptId,
        hitObjectId: hit.objectId,
        hitExcerpt: hit.excerpt,
        bundle: path.basename(bundlePath),
        verify: path.basename(verifyPath),
        cite: path.basename(citePath),
        verified: true,
      });
    }

    const status = await session.rpc(requestId, 'tools/call', {
      name: 'knolo_status',
      arguments: {},
    });
    assert.equal(status.result?.structuredContent?.mounts?.[0]?.stateRoot, pin.stateRoot);
  } finally {
    session.child.kill('SIGTERM');
  }

  const tamperedPath = path.join(tempRoot, 'tampered.v5');
  const tamperedBytes = Buffer.from(sourceBytes);
  tamperedBytes[tamperedBytes.length - 1] ^= 1;
  await writeFile(tamperedPath, tamperedBytes);
  const tamperFailure = commandMustFail('knolo', ['verify', tamperedPath], receiverEnv);

  await copyFile(sourceImage, path.join(proofDir, 'skills.v5'));
  await copyFile(path.join(publisherBox, 'policy.json'), path.join(proofDir, 'policy.json'));
  await writeFile(path.join(proofDir, 'pins.json'), `${JSON.stringify(pins, null, 2)}\n`, 'utf8');
  await writeFile(
    path.join(proofDir, 'verification.json'),
    `${JSON.stringify({
      builtWith: {
        box: '0.1.4',
        mcp: '0.2.6',
        cli: '6.2.13',
      },
      image: {
        sha256: pin.sha256,
        stateRoot: pin.stateRoot,
        sizeBytes: sourceBytes.length,
      },
      scopes: Object.keys(pins.scopes),
      defaultPolicy: policy.default,
      policyPrincipals: [...new Set(policy.rules.map((rule) => rule.principal))],
      queries: searchProofs,
      tamperCheck: {
        rejected: true,
        failureExcerpt: tamperFailure.slice(0, 500),
      },
      claimsBoundary: 'Receipts establish retrieval integrity, not factual correctness or evaluation validity.',
    }, null, 2)}\n`,
    'utf8'
  );

  // Keep the offline reviewer UI synchronized with the exact receipts and pin from this build.
  const demoDataPath = path.join(packRoot, 'demo', 'demo-data.js');
  let demoDataSource = await readFile(demoDataPath, 'utf8');
  demoDataSource = demoDataSource
    .replace(/imageSha256:\\s*"[^"]+"/, `imageSha256: "${pin.sha256}"`)
    .replace(/stateRoot:\\s*"[^"]+"/, `stateRoot: "${pin.stateRoot}"`);
  const proofCommit = process.env.GITHUB_SHA;
  if (proofCommit) {
    demoDataSource = demoDataSource.replace(
      /proofCommit:\\s*"[^"]+"/,
      `proofCommit: "${proofCommit}"`
    );
  }
  const receiptIdsBlock = [
    'receiptIds: {',
    `  canary: "${searchProofs[0].receiptId}",`,
    `  denominators: "${searchProofs[1].receiptId}",`,
    `  annotation: "${searchProofs[2].receiptId}"`,
    '}',
  ].join('\\n');
  demoDataSource = demoDataSource.replace(
    /receiptIds:\\s*\\{[\\s\\S]*?\\n\\s*\\}/,
    receiptIdsBlock
  );
  await writeFile(demoDataPath, demoDataSource, 'utf8');

  console.log(JSON.stringify({
    ok: true,
    pin: pin.sha256,
    stateRoot: pin.stateRoot,
    receiptsVerified: searchProofs.length,
    tamperRejected: true,
  }, null, 2));

  // Keep this value referenced so CI logs can be inspected if a builder changes behavior.
  assert.ok(buildOutput.length >= 0);
}

try {
  await main();
} finally {
  await rm(tempRoot, { recursive: true, force: true });
}
