import { chromium } from 'playwright-core'
const [, , origin, name, mode='table'] = process.argv
const browser = await chromium.launch({channel:'chrome',headless:true})
try {
  const page = await browser.newPage()
  page.setDefaultTimeout(15000)
  await page.goto(origin)
  await page.getByLabel('员工账号').fill(name)
  await page.getByLabel('密码').fill('updated-test-password')
  await page.getByRole('button',{name:'登录'}).click()
  await page.getByRole('button',{name:'新建会话'}).click()
  await page.getByLabel('年报问题').fill(mode==='growth'?'请分别从贵州茅台2023年和2024年年报的合并利润表提取当年营业收入（元），用表格和折线图展示，并计算2024年相对2023年的增长率。':mode==='table'?'五粮液2024年合并利润表的营业收入是多少元？请列成表格并给出原文出处。':'五粮液2024年合并利润表的营业收入是多少元？请给出年报原文引用。')
  const created = page.waitForResponse(r=>r.url().endsWith('/chat-tasks') && r.status()===202)
  await page.getByRole('button',{name:'发送问题'}).click()
  const task=await (await created).json()
  await page.reload()
  for (let i=0;i<128;i++) {
    const snap=await (await page.request.get(origin+'/api/v1/chat-tasks/'+task.task_id)).json()
    if (!['running','queued'].includes(snap.status)) {
      console.log('UI_TASK',mode,snap.status)
      if(snap.status!=='completed') throw Error('服务器未交付')
      break
    }
    await page.waitForTimeout(1000)
  }
  await page.locator('.answer').first().waitFor()
  const body = await page.locator('.answer').first().innerText()
  console.log('BROWSER',body.slice(0,220))
  if (mode==='growth') {
    if (!body.includes('15.71%')) throw Error('增长率不匹配')
    await page.getByRole('button',{name:'增长率',exact:true}).click()
    const plot=page.getByRole('img',{name:'财务指标图表'})
    await plot.scrollIntoViewIfNeeded()
    await plot.locator('canvas').waitFor()
    const box=await plot.boundingBox()
    await plot.click({position:{x:(box.width+41)/2,y:180}})
    const opened=page.locator('details[open]')
    await opened.getByText(/本期报表比较行/).waitFor()
    await opened.locator('.amount').filter({hasText:'147693604994.14'}).click()
  } else {
    if (!body.replaceAll(',','').includes('89175178322.7')) throw Error('金额不匹配')
    await page.locator(mode==='table'?'.amount':'.chip').first().click()
  }
  await page.waitForFunction(()=>document.querySelector('.paper img')?.naturalWidth>0)
  console.log('PNG_OK',await page.locator('.evidence small').first().innerText())
} finally { await browser.close() }
