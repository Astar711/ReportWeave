export type Progress = { seq: number; stage: string; elapsed_ms: number }
export type Frame = { type: 'progress'; data: Progress } | { type: 'reset'; seq: number } | { type: 'end' }

// 网络分片可能切开中文字符或 CRLF，必须累计至完整空行再解析。
export async function* frames(stream: ReadableStream<Uint8Array>): AsyncGenerator<Frame> {
  const reader = stream.getReader()
  const decoder = new TextDecoder()
  let pending = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) return
      pending += decoder.decode(value, { stream: true })
      let boundary
      while ((boundary = /\r?\n\r?\n/.exec(pending))) {
        const lines = pending.slice(0, boundary.index).split(/\r?\n/)
        pending = pending.slice(boundary.index + boundary[0].length)
        const type = lines.find(l => l.startsWith('event:'))?.slice(6).trim()
        if (!type) continue
        const data = JSON.parse(lines.filter(l => l.startsWith('data:')).map(l => l.slice(5)).join('\n'))
        if (type === 'end' && ['completed','failed','cancelled','timed_out'].includes(data.status)) {
          yield { type }
          return
        }
        if (!Number.isSafeInteger(data.seq) || data.seq < 0) throw Error('无效游标')
        if (type === 'reset') yield { type, seq: data.seq }
        else if (type === 'progress' && ['running','model','tool','verification','repair'].includes(data.stage)
            && Number.isSafeInteger(data.elapsed_ms) && data.elapsed_ms >= 0 && data.seq > 0) {
          yield { type, data }
        } else throw Error('事件格式错误')
      }
      if (pending.length > 65536) throw Error('事件过长')
    }
  } finally {
    await reader.cancel()
  }
}
