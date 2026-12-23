/** Wire coordinates, shared by UVTT conversion, the editor and the live board. */
const columns = [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ", ..."ABCDEFGHIJ".split("").map(c => "A" + c)];
export const MAX_SIDE = columns.length;
export function cellName(x, y) {
  return columns[x] && y >= 0 && y < MAX_SIDE ? columns[x] + (y + 1) : undefined;
}
export function coords(name) {
  const match = typeof name === "string" && /^([a-z]{1,2})([1-9][0-9]?)$/i.exec(name);
  if (!match) return [-1, -1];
  const x = columns.indexOf(match[1].toUpperCase()), y = Number(match[2]) - 1;
  return x >= 0 && y < MAX_SIDE ? [x, y] : [-1, -1];
}
