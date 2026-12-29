/** Share work only while it is in flight, including a failed request. */
export function once<T>(load: () => Promise<T>): () => Promise<T> {
  let pending: Promise<T> | undefined;
  return () => pending ??= Promise.resolve().then(load).finally(() => { pending = undefined; });
}
