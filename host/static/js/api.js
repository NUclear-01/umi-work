export async function apiFetch(path, options = {}) {
  const opts = Object.assign({ credentials: "same-origin" }, options);
  if (opts.body != null && typeof opts.body === "object" && !(opts.body instanceof FormData)
      && !(opts.body instanceof Blob) && !(opts.body instanceof URLSearchParams)) {
    opts.headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, opts);
  const ct = resp.headers.get("content-type") || "";
  const data = ct.includes("application/json") ? await resp.json().catch(() => ({})) : await resp.text();
  if (!resp.ok) {
    const err = new Error((data && (data.detail || data.error || data.message)) || `HTTP ${resp.status}`);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

export const apiGet = (path) => apiFetch(path);
export const apiPost = (path, body) => apiFetch(path, { method: "POST", body: body === undefined ? {} : body });
export const apiPut = (path, body) => apiFetch(path, { method: "PUT", body });
export const apiPatch = (path, body) => apiFetch(path, { method: "PATCH", body });
export const apiDelete = (path) => apiFetch(path, { method: "DELETE" });

export async function uploadFile(file, sid, name) {
  if (!sid) throw new Error("缺少会话 id，无法上传文件");
  const fd = new FormData();
  fd.append("file", file, name || file.name || "unnamed");
  return apiFetch(`/api/upload/${encodeURIComponent(sid)}`, { method: "POST", body: fd });
}

export async function readSseStream(body, onEvent, onChunk) {
  if (!body) return;
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buf = "";
  const flushFrame = (frame) => {
    const payloads = [];
    for (const rawLine of frame.split(/\r?\n/)) {
      if (rawLine.startsWith(":")) continue;
      if (rawLine.startsWith("data:")) payloads.push(rawLine.slice(5).replace(/^ /, ""));
    }
    if (!payloads.length) return;
    let ev;
    try {
      ev = JSON.parse(payloads.join("\n"));
    } catch { return; }
    try {
      onEvent(ev);
    } catch (err) {
      console.error("SSE event handler error", err, ev);
    }
  };
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    onChunk?.();
    buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let idx;
    while ((idx = buf.indexOf("\n\n")) !== -1) {
      flushFrame(buf.slice(0, idx));
      buf = buf.slice(idx + 2);
    }
  }
  if (buf.trim()) flushFrame(buf);
}
