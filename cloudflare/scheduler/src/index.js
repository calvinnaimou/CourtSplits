// Dispatches .github/workflows/refresh-live-data.yml on main (design doc
// §4.3.9). No retries, no time-zone logic: the next firing is the retry,
// and the pipeline decides whether there is anything to do.
const REPO = "calvinnaimou/CourtSplits";
const WORKFLOW = "refresh-live-data.yml";
const API_VERSION = "2022-11-28";

export async function dispatch(env, fetchImpl = fetch) {
  const res = await fetchImpl(
    `https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": "courtsplits-scheduler",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ ref: "main", return_run_details: true }),
    },
  );
  const text = await res.text();
  if (res.status === 200 || res.status === 204) {
    let runId = null;
    try { runId = JSON.parse(text).workflow_run_id ?? null; } catch { /* 204 has no body */ }
    console.log(JSON.stringify({ dispatched: true, status: res.status, workflow_run_id: runId }));
    return { ok: true, status: res.status, runId };
  }
  console.log(JSON.stringify({ dispatched: false, status: res.status, body: text.slice(0, 200) }));
  return { ok: false, status: res.status };
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(dispatch(env));
  },
  async fetch() {
    return new Response("Not found", { status: 404 });
  },
};
