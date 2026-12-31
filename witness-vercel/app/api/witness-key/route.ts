import { createPrivateKey, createPublicKey, createHash } from "node:crypto";
import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  const encoded = process.env.WITNESS_SIGNING_PRIVATE_KEY_B64;
  if (!encoded) {
    return NextResponse.json({ error: "witness signing key is not configured" }, { status: 503 });
  }
  const privateKey = createPrivateKey(Buffer.from(encoded, "base64").toString("utf8"));
  const publicKey = createPublicKey(privateKey);
  const publicPem = publicKey.export({ format: "pem", type: "spki" }).toString();
  const publicDer = publicKey.export({ format: "der", type: "spki" });
  const keyId = createHash("sha256").update(publicDer).digest("hex");
  return NextResponse.json({
    key_id: keyId,
    algorithm: "Ed25519",
    public_key_pem: publicPem,
  }, { headers: { "Cache-Control": "public, max-age=300" } });
}
