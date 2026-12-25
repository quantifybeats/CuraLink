// Calls used by the swarm screens. The login token is added by authFetch.js.
export async function getJson(path) {
  const response = await fetch(`/api/v1/swarm/${path}`);
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response.json();
}

export async function decideApproval(id, approve) {
  const response = await fetch(`/api/v1/swarm/approvals/${id}?approve=${approve}`, { method: 'POST' });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || 'The decision could not be saved.');
  return data;
}
