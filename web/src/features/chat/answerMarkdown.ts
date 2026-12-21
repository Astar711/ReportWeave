import MarkdownIt from 'markdown-it'

// 仅允许排版。禁止模型创建外链、图片请求和可执行 HTML，原页入口仍由授权组件生成。
const md = new MarkdownIt({html:false, linkify:false, breaks:true, maxNesting:12})
  .disable(['image','link','autolink'])
md.renderer.rules.table_open = () => '<div class="table-wrap"><table>'
md.renderer.rules.table_close = () => '</table></div>'

// 兼容旧接口返回的历史文本。保留年报原文和定位数据，仅清理展示文案。
const terms:Record<string,string> = {
  list_reports:'年报目录', search_report_content:'年报检索', facts:'财务数据', citations:'原文引用',
  pending_review:'待核实资料', verification_feedback:'核对意见', row_evidence:'表格原文',
  reference_only:'定位线索', document_version_id:'年报版本', chunk_id:'原文位置',
  comparisons:'对比结果', fact_ids:'数据来源', unavailable:'暂无资料',
}
const term = new RegExp('(?<![a-z0-9_])`?('+Object.keys(terms).join('|')+')(?:\\(\\))?`?(?![a-z0-9_])','gi')
export function readerText(text:string) {
  return text.replace(/[（(](?:依据|据|根据|来自)\s*`?list_reports`?(?:\(\))?\s*(?:工具)?(?:返回的)?(?:收录清单|结果|目录)?[）)]/gi,'')
    .replace(term,(_,key:string)=>terms[key.toLowerCase()]!)
}

// 对旧版目录段落按公司分行。只重排明确的“公司（代码）收录年份”列表。
function directory(text:string) {
  return text.replace(/^当前可查看的年报范围如下[：:]([^。\n]+)。/u, (original,items:string)=>{
    const rows=items.split('；')
    const matches=rows.map(row=>row.trim().match(/^([^（\n]{1,40}（\d{6}）)收录\s*([\d、，,\s]+)(?:[一二三四五六七八九十]+个)?年度年报$/u))
    if (!matches.every(Boolean)) return original
    return '目前可查阅以下公司的年报。\n\n'+matches.map(m=>'- **'+m![1]+'**　'+m![2]!.trim()+' 年').join('\n')+'\n\n'
  }).replace('以上是可查阅的年报年度范围，不是某项财务指标。','')
}

export function formatAnswer(source:string) {
  const body:string[]=[], notes=new Set<string>()
  for (const line of source.split(/\r?\n/)) {
    if (!line.startsWith('限制：')) { body.push(readerText(line)); continue }
    const note=line.slice(3).trim()
    if (/^可查范围来自\s*`?list_reports`?\s*工具返回的收录清单，该清单不含年报正文页码或段落出处，因此未生成\s*\x60?facts\x60?、\x60?citations\x60?\s*引用项。?$/i.test(note)) continue
    if (note) notes.add(readerText(note))
  }
  const text=directory(body.join('\n').trim())
  return {html:md.render(text),notes:[...notes].filter(note=>!text.includes(note)).map(note=>md.render(note))}
}
