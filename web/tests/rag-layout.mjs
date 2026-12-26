// Run with Vite active. Use delayed fixtures so progress is observable on fast machines.
import {chromium} from 'playwright-core'
import assert from 'node:assert/strict'
const browser=await chromium.launch({channel:'chrome'})
const id='abcdef0123456789'.repeat(3)
const now=new Date().toISOString()
const sample={pages:1,parsed:1,cleaned:1,count:1,samples:[],stats:{text_chunks:1,table_chunks:0}}
try{
 const p=await browser.newPage()
 p.setDefaultTimeout(3500)
 const errors=[]
 p.on('pageerror',e=>{errors.push(e);console.error(e.message)})
 await p.route('**/layout-test',r=>r.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><main id="app" class="rag-main"></main>'}))
 await p.route('**/api/v1/**',async r=>{
   const key=new URL(r.request().url()).pathname.split('/').pop()
   const fixtures={
     catalog:[{id:'kb',name:'财务年报',status:'active'}],
     components:{slicing:{parser:{type:'string',default:'pymupdf',enum:['pymupdf']}},retrieval:{}},
     kb:{index_version:id,profiles:[{id,created_at:now,config:{name:'关键词 · 默认',slicing:{parser:'pymupdf'},retrieval:{}}}],releases:[],bound_count:1,can_manage_index:true,documents:[{document_version_id:'doc',report_year:2023,stock_code:'000333'}]},
     builds:[{version:'v'+id,base:id,profile:id,created_at:now,status:'running',progress:1,total:4}],
     lifecycle:{current:id,previous:null},history:[],benchmark:{cases:[{id,kind:'text',split:'dev'}]},experiments:sample
   }
   if(key==='benchmark'&&r.request().method()==='POST'){
     const plans=Object.keys(r.request().postDataJSON().strategies)
     if(plans.length!==3)errors.push('Duplicate strategy lost')
     await new Promise(resolve=>setTimeout(resolve,500))
     return r.fulfill({status:400,json:{detail:'测试评估失败'}})
   }
   if(key==='experiments')await new Promise(resolve=>setTimeout(resolve,1400))
   await r.fulfill({json:fixtures[key]??{}})
 })
 await p.goto(process.env.RAG_URL||'http://127.0.0.1:5173/layout-test')
 await p.evaluate(async()=>{
   const source=await (await fetch('/src/features/rag/WorkbenchPage.vue')).text()
   const {createApp}=await import(source.match(/"([^"]+deps\/vue\.js[^"]*)"/)[1])
   await import('/src/styles.css')
   const {default:Workbench}=await import('/src/features/rag/WorkbenchPage.vue')
   createApp(Workbench).mount('#app')
 })
 for(const width of [1366,375]){
   await p.setViewportSize({width,height:820})
   const tabs=p.locator('.tabs button')
   await tabs.first().waitFor()
   assert.equal(await tabs.count(),7)
   for(const tab of await tabs.all()){
     await tab.click()
     const name=await tab.innerText()
     if(name==='索引构建')await p.getByText('25%',{exact:true}).waitFor()
     if(name==='质量评估'){
       await p.getByLabel('关键词 · 默认').last().check()
       await p.getByText('运行本批评估').click()
       await p.locator('progress').waitFor()
       await p.locator('progress').waitFor({state:'hidden'})
       await p.getByRole('alert').waitFor()
     }
     if(name==='上传实验'){
       await p.getByLabel('年报 PDF').setInputFiles({name:'test.pdf',mimeType:'application/pdf',buffer:Buffer.from('test')})
       await p.getByPlaceholder('六位代码').fill('000333')
       await p.getByLabel('年报年度').fill('2023')
       await p.getByText('预览全文切分',{exact:true}).click()
       await p.locator('progress:not([value])').waitFor()
       await p.getByText('已等待 1 秒').waitFor()
       await p.locator('progress').waitFor({state:'hidden'})
       await p.getByText(/清洗后 1 块/).waitFor()
     }
     assert(!(await p.locator('body').innerText()).includes(id.slice(0,6)))
     const size=await p.evaluate(()=>document.documentElement.scrollWidth)
     console.log(width,name,size)
     assert(size<=width)
   }
 }
 assert.deepEqual(errors,[])
}finally{await browser.close()}
