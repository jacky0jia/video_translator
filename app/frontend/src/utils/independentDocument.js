export const documentUrl = (taskId, language, context) => `/api/tasks/${encodeURIComponent(taskId)}/documents/${encodeURIComponent(language)}/${context}`;
export async function requestDocument(url, method = 'GET', body, fetcher = fetch) {
  const response = await fetcher(url, { method, cache: 'no-store', ...(body === undefined ? {} : {headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)}) });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data || !Array.isArray(data.rows) || typeof data.revision !== 'string') {
    const error = new Error('Document unavailable'); error.status = response.status; error.code = response.headers?.get?.('X-Document-Error-Code'); throw error;
  }
  return data;
}
export function dubbedMedia(document) {
  if(document?.audio_status !== 'current') return null;
  const path = document.video_path || document.audio_path;
  return typeof path === 'string' && path.startsWith('/static/output/') && !/[\\?#]/.test(path) ? path : null;
}
