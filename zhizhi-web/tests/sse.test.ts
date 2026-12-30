import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { StreamEvent } from "../src/types.ts";
import { parseSseFrame, readSseStream } from "../src/utils/sse.ts";

describe("parseSseFrame", () => {
  it("parses a Gewu assistant delta with correlation fields", () => {
    const event = parseSseFrame(
      'event: assistant_delta\ndata: {"type":"assistant_delta","message_id":"m1","content":"你好","request_id":"r1","conversation_id":"c1"}',
    );

    assert.equal(event?.event, "assistant_delta");
    assert.equal(event?.data.message_id, "m1");
    assert.equal(event?.data.content, "你好");
  });

  it("supports CRLF frames and ignores invalid JSON", () => {
    assert.equal(parseSseFrame("event: done\r\ndata: {}\r\n")?.event, "done");
    assert.equal(parseSseFrame("event: message\ndata: not-json"), null);
  });

  it("captures SSE id fields and ignores keepalive comments", () => {
    assert.equal(parseSseFrame(": keepalive"), null);
    const frame = parseSseFrame(
      'id: 1735500000000-0\nevent: done\ndata: {"run_id":"r1","duration_ms":420}',
    );
    assert.equal(frame?.id, "1735500000000-0");
    assert.equal(frame?.event, "done");
    assert.equal(frame?.data.duration_ms, 420);
  });

  it("handles CRLF frame boundaries split across TCP chunks", async () => {
    const encoder = new TextEncoder();
    const chunks = [
      'id: 1-0\r\nevent: assistant_delta\r\ndata: {"message_id":"m1","content":"A"}\r',
      '\n\r',
      '\nid: 2-0\r\nevent: done\r\ndata: {"run_id":"r1"}\r\n\r\n',
    ];
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) {
          controller.enqueue(encoder.encode(chunk));
        }
        controller.close();
      },
    });
    const events: StreamEvent[] = [];
    await readSseStream(new Response(stream), (event) => {
      events.push(event);
    });
    assert.equal(events.length, 2);
    assert.equal(events[0].id, "1-0");
    assert.equal(events[0].event, "assistant_delta");
    assert.equal(events[1].id, "2-0");
    assert.equal(events[1].event, "done");
  });
});
