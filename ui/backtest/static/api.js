// 跟伺服器要資料，網址見 `server.py`。

/** 失敗時，錯誤的訊息是伺服器寫的原因。 */
export async function call(path, options) {
  const response = await fetch(`api/${path}`, options);
  if (response.ok) return response.json();
  const { detail } = await response.json().catch(() => ({}));
  throw new Error(typeof detail === "string" ? detail : response.statusText);
}

/** 某一次執行的資料。 */
export const read = (run, path, signal) =>
  call(`runs/${encodeURIComponent(run.name)}/${path}`, { signal });
