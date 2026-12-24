/** A signal that ends a request after `ms`. AbortSignal.timeout() does the same, but Safari has it only since version 16. */
export function patience(ms) {
  const ctrl = new AbortController();
  setTimeout(() => ctrl.abort(), ms);
  return ctrl.signal;
}
