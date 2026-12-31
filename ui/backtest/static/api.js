// 跟伺服器拿某一次執行的資料，網址見 `server.py`。

export async function read(run, path, signal) {
  const response = await fetch(`api/runs/${encodeURIComponent(run.name)}/${path}`, { signal });
  if (!response.ok) throw new Error(response.statusText);
  return response.json();
}
