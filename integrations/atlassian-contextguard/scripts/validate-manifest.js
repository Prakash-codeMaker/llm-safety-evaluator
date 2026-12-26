import { readFile, access } from 'node:fs/promises';
import { parseDocument } from 'yaml';

const manifestText = await readFile(new URL('../manifest.yml', import.meta.url), 'utf8');
const document = parseDocument(manifestText, { uniqueKeys: true, prettyErrors: true });
if (document.errors.length) {
  console.error(document.errors.map((error) => error.message).join('\n'));
  process.exit(1);
}
const manifest = document.toJS();
const fail = (message) => {
  console.error(`Manifest validation failed: ${message}`);
  process.exitCode = 1;
};
const modules = manifest?.modules || {};
const functions = new Set((modules.function || []).map((entry) => entry.key));
const resourceKeys = new Map((manifest.resources || []).map((entry) => [entry.key, entry.path]));

if (!manifest.app?.id?.match(/^ari:cloud:ecosystem::app\/[0-9a-fA-F-]{36}$/)) {
  fail('app.id must use the Forge app ARI format. Run forge register after logging in to replace the placeholder.');
}
for (const [moduleName, moduleEntries] of Object.entries(modules)) {
  if (!Array.isArray(moduleEntries)) continue;
  for (const entry of moduleEntries) {
    if (entry.function && !functions.has(entry.function)) {
      fail(`${moduleName} module "${entry.key}" references missing function "${entry.function}".`);
    }
    if (entry.resolver?.function && !functions.has(entry.resolver.function)) {
      fail(`${moduleName} module "${entry.key}" references missing resolver function "${entry.resolver.function}".`);
    }
    if (entry.resource && !resourceKeys.has(entry.resource)) {
      fail(`${moduleName} module "${entry.key}" references missing resource "${entry.resource}".`);
    }
  }
}

for (const [key, path] of resourceKeys) {
  try { await access(new URL(`../${path}`, import.meta.url)); }
  catch { fail(`resource "${key}" points to missing file "${path}".`); }
}

const mcpModules = modules['rovo:mcp'] || [];
if (mcpModules.length > 1) fail('Forge apps may define at most one rovo:mcp module.');
if (mcpModules.length) {
  const metadata = manifest.app?.rovo;
  if (!metadata?.tag || !metadata?.description || !Array.isArray(metadata?.keywords)) {
    fail('Apps with rovo:mcp must define app.rovo tag, description and keywords metadata.');
  } else {
    if (metadata.tag.length > 8) fail('app.rovo.tag must not exceed 8 characters.');
    if (metadata.description.length > 100) fail('app.rovo.description must not exceed 100 characters.');
    if (metadata.keywords.some((keyword) => typeof keyword !== 'string')) {
      fail('Every app.rovo keyword must be a string.');
    } else if (metadata.keywords.reduce((sum, keyword) => sum + keyword.length, 0) > 50) {
      fail('The combined length of app.rovo keywords must not exceed 50 characters.');
    }
  }
  for (const mcp of mcpModules) {
    if (!/^[a-zA-Z0-9_-]+$/.test(mcp.key || '')) fail(`Rovo MCP key "${mcp.key}" contains unsupported characters.`);
    if ((mcp.tools || []).length > 50) fail(`Rovo MCP "${mcp.key}" exposes more than 50 tools.`);
  }
}
for (const agent of modules['rovo:agent'] || []) {
  if (!/^[a-zA-Z0-9_-]+$/.test(agent.key || '')) fail(`Rovo Agent key "${agent.key}" contains unsupported characters.`);
  if ((agent.name || '').length > 30) fail(`Rovo Agent name "${agent.name}" exceeds the 30 character limit.`);
}

const actionKeys = new Set((modules.action || []).map((entry) => entry.key));
for (const agent of modules['rovo:agent'] || []) {
  for (const action of agent.actions || []) {
    if (!actionKeys.has(action)) fail(`Rovo Agent "${agent.key}" references missing action "${action}".`);
  }
}
for (const mcp of modules['rovo:mcp'] || []) {
  if ((mcp.name || '').length > 30) fail(`Rovo MCP name "${mcp.name}" exceeds the 30 character limit.`);
  for (const action of mcp.tools || []) {
    if (!actionKeys.has(action)) fail(`Rovo MCP "${mcp.key}" references missing action "${action}".`);
  }
}
if (!modules['jira:issuePanel']?.length) fail('At least one jira:issuePanel module is required for this project.');
if (process.exitCode) process.exit(process.exitCode);
console.log('Forge manifest YAML and internal references are structurally valid.');
console.log('Note: This is an offline structural check; authenticated Forge CLI lint remains required before deployment.');
