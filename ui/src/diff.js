export function wordDiff(before = '', proposal = '') {
  const tokenize = (value) =>
    String(value ?? '').match(/[\p{L}\p{M}\p{N}_]+|\s+|[^\p{L}\p{M}\p{N}_\s]/gu) || [];
  const left = tokenize(before),
    right = tokenize(proposal),
    parts = [];
  function add(type, value) {
    if (!value) return;
    if (parts.at(-1)?.type === type) parts.at(-1).text += value;
    else parts.push({ type, text: value });
  }
  let start = 0,
    endLeft = left.length,
    endRight = right.length;
  while (start < endLeft && start < endRight && left[start] === right[start]) start++;
  while (endLeft > start && endRight > start && left[endLeft - 1] === right[endRight - 1]) {
    endLeft--;
    endRight--;
  }
  add('same', left.slice(0, start).join(''));
  const width = endRight - start + 1,
    cells = (endLeft - start + 1) * width;
  if (cells <= 1500000) {
    const scores = new Uint32Array(cells);
    const index = (row, col) => (row - start) * width + col - start;
    for (let row = endLeft - 1; row >= start; row--)
      for (let col = endRight - 1; col >= start; col--) {
        scores[index(row, col)] =
          left[row] === right[col]
            ? 1 + scores[index(row + 1, col + 1)]
            : Math.max(scores[index(row + 1, col)], scores[index(row, col + 1)]);
      }
    let row = start,
      col = start;
    while (row < endLeft && col < endRight) {
      if (left[row] === right[col]) {
        add('same', left[row++]);
        col++;
      } else if (scores[index(row + 1, col)] >= scores[index(row, col + 1)])
        add('removed', left[row++]);
      else add('added', right[col++]);
    }
    add('removed', left.slice(row, endLeft).join(''));
    add('added', right.slice(col, endRight).join(''));
  } else {
    add('removed', left.slice(start, endLeft).join(''));
    add('added', right.slice(start, endRight).join(''));
  }
  add('same', left.slice(endLeft).join(''));
  return parts;
}
