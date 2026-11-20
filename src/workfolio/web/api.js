import { $ } from "./ui.js";
const token = $('meta[name="workfolio-token"]').content;
async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {
      'X-Workfolio-Token': token,
      'Content-Type': 'application/json'
    },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error('The local server could not complete the request.');
  }
  if (!response.ok) throw new Error(data.error || 'Request failed.');
  return data;
}
export { api };
