import { expect, test } from 'vitest'
import { frames, type Frame } from '../src/shared/api/sse'

async function decode(body: string) {
  const chunks = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const byte of new TextEncoder().encode(body)) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  })
  const result: Frame[] = []
  for await (const item of frames(chunks)) result.push(item)
  return result
}

test('逐字节分片、中文注释、心跳、CRLF 和终态', async () => {
  const input = ': 心跳\r\n\r\nid: 2\r\nevent: progress\r\ndata: {"seq":2,"stage":"model","elapsed_ms":5}\r\n\r\n'
  expect(await decode(input + 'event: end\ndata: {"status":"completed"}\n\n')).toEqual([
    {type:'progress',data:{seq:2,stage:'model',elapsed_ms:5}}, {type:'end'},
  ])
})
test('丢弃半帧，拒绝非公开阶段', async () => {
  expect(await decode('event: reset\ndata: {"seq":9}\n\nevent: pro')).toEqual([{type:'reset',seq:9}])
  await expect(decode('event: progress\ndata: {"seq":1,"stage":"private","elapsed_ms":1}\n\n')).rejects.toThrow()
})
