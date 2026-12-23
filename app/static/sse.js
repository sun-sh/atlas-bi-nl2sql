export function parseSseFrame(frame) {
  let event = "message";
  const data = [];
  frame.split(/\r?\n/).forEach((line) => {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  });
  if (!data.length) return null;
  const raw = data.join("\n");
  try {
    return { event, data: JSON.parse(raw) };
  } catch {
    return { event: "error", data: { message: "流式响应解析失败" } };
  }
}

export function consumeSseBuffer(buffer, onFrame, { flush = false } = {}) {
  let rest = String(buffer || "").replace(/\r\n/g, "\n");
  let index = rest.indexOf("\n\n");
  while (index >= 0) {
    const frame = rest.slice(0, index);
    rest = rest.slice(index + 2);
    const parsed = parseSseFrame(frame);
    if (parsed) onFrame(parsed);
    index = rest.indexOf("\n\n");
  }
  if (flush && rest.trim()) {
    const parsed = parseSseFrame(rest);
    if (parsed) onFrame(parsed);
    return "";
  }
  return rest;
}
