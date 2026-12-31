export default function Home() {
  return (
    <main style={{ fontFamily: "system-ui", maxWidth: 720, margin: "4rem auto", padding: "0 1rem" }}>
      <h1>GHOSTCAP Independent Evidence Witness</h1>
      <p>Evidence API is available at <code>/api/witness</code>.</p>
      <p>Write operations require a GitHub Actions OIDC identity bound to the approved repository, branch, and workflow.</p>
      <p>Health: <a href="/health">/health</a></p>
    </main>
  );
}
