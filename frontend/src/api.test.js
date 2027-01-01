import assert from "node:assert/strict";
import test from "node:test";

test("streamChat preserves token spaces across split SSE line endings", async (t) => {
  const previousStorage = globalThis.localStorage;
  const previousFetch = globalThis.fetch;
  globalThis.localStorage = { getItem: () => null };
  t.after(() => {
    globalThis.localStorage = previousStorage;
    globalThis.fetch = previousFetch;
  });

  const encoder = new TextEncoder();
  const chunks = [
    "event: token\r\ndata: I am\r",
    "\n\r\nevent: token\r\ndata:  Cortex\r\n\r\n",
    "event: token\r\ndata:  \r\n\r\n",
    "event: token\r\ndata: ready.\r\n\r\n",
    'event: done\r\ndata: {"citations":[]}\r\n\r\n',
  ];
  globalThis.fetch = async () => ({
    ok: true,
    body: new ReadableStream({
      start(controller) {
        chunks.forEach((chunk) => controller.enqueue(encoder.encode(chunk)));
        controller.close();
      },
    }),
  });

  const { streamChat } = await import("./api.js");
  const events = [];
  await streamChat({ message: "test" }, (event, data) => events.push([event, data]));

  assert.equal(
    events.filter(([event]) => event === "token").map(([, data]) => data).join(""),
    "I am Cortex ready.",
  );
  assert.deepEqual(events.at(-1), ["done", '{"citations":[]}']);
});
