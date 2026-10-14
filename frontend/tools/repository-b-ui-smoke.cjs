// Real production UI/API/ledger/NTFS/LPAC, explicitly fixed model, zero cloud calls.
const {spawn,spawnSync}=require('node:child_process');
const {createInterface}=require('node:readline');
const fs=require('node:fs'); const path=require('node:path'); const assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const repo=path.resolve(__dirname,'../..'), output=path.join(repo,'validation/repository-b-ui');
fs.mkdirSync(output,{recursive:true});
const python=process.env.P0_PYTHON || path.join(repo,'.venv/Scripts/python.exe');
(async()=>{
 const child=spawn(python,[path.join(repo,'backend/tools/serve_p0_ui_fixture.py')],{cwd:repo,
  env:{...process.env,PYTHONUTF8:'1',ROM_B_FIXTURE:'1'},stdio:['pipe','pipe','inherit']});
 const lines=createInterface({input:child.stdout}); const messages=[]; const listeners=[];
 lines.on('line',line=>{messages.push(line); for(const fn of [...listeners])fn(line);});
 function waitLine(predicate){return new Promise((resolve,reject)=>{const previous=messages.find(predicate); if(previous)return resolve(previous);
  const timer=setTimeout(()=>reject(new Error('fixture response timeout')),60000);
  const fn=line=>{if(predicate(line)){clearTimeout(timer);listeners.splice(listeners.indexOf(fn),1);resolve(line);}};listeners.push(fn);});}
 async function command(value,response){messages.length=0; const pending=waitLine(line=>line===response);child.stdin.write(value+'\n');await pending;}
 let browser; const errors=[], checks=[], browserDiagnostics={consoleErrors:[],failedRequests:[],failedResponses:[]};
 try{
  const fixture=JSON.parse(await waitLine(line=>line.startsWith('{')&&line.includes('local_project')));
  browser=await chromium.launch({channel:'msedge',headless:true}); const page=await browser.newPage({viewport:{width:1440,height:1100},acceptDownloads:true});
  page.setDefaultTimeout(30000);page.on('pageerror',e=>errors.push(e.message));
  page.on('console',entry=>{if(entry.type()==='error'&&browserDiagnostics.consoleErrors.length<40)
    browserDiagnostics.consoleErrors.push(entry.text().slice(0,2000));});
  page.on('requestfailed',request=>{if(browserDiagnostics.failedRequests.length<40)
    browserDiagnostics.failedRequests.push({url:request.url().split('?')[0],error:request.failure()?.errorText});});
  page.on('response',response=>{if(response.status()>=400&&browserDiagnostics.failedResponses.length<40)
    browserDiagnostics.failedResponses.push({url:response.url().split('?')[0],status:response.status()});});
  page.on('response',async response=>{if(response.url().includes('repository-projects')&&response.status()>=400)
    console.error('B_API_FAILURE',response.status(),response.url(),await response.text());});
  let panel;
  async function open(){await page.goto(fixture.ui);await page.getByRole('button',{name:'项目工作区',exact:true}).click();
   await page.getByText('本地项目：确认扫描范围',{exact:true}).click();
   panel=page.locator('details').filter({has:page.getByText('本地项目：确认扫描范围',{exact:true})});}
  async function intake(goal, linked=false){
   await panel.getByLabel('项目目录',{exact:true}).fill(fixture.local_project);
   await panel.getByLabel('修复目标',{exact:true}).fill(goal);
   const all='module.py\nother.py\ntest_module.py';
   await panel.getByLabel('允许模型读取的文件',{exact:true}).fill(all+(linked?'\nnote.txt':''));
   await panel.getByLabel('允许修改的业务文件（最多四个）',{exact:true}).fill('module.py\nother.py');
   await panel.getByLabel('原有测试及必须保护的辅助文件',{exact:true}).fill('test_module.py');
   await panel.getByLabel('固定测试需要的全部 Python 文件',{exact:true}).fill(all);
   await panel.getByLabel('允许本机读取并监测的文件（包含上述文件）',{exact:true}).fill(all+(linked?'\nnote.txt':''));
   if(linked)await panel.getByRole('checkbox',{name:/本次是当前任务的继续或重新选范围/}).check();
   await panel.getByRole('button',{name:'查看文件范围',exact:true}).click();
   await panel.getByRole('checkbox',{name:'允许本机读取并建立上述文件的快照',exact:true}).check();
   await panel.getByRole('checkbox',{name:/确认列出的原有测试/}).check();
   await panel.getByRole('button',{name:'确认并在本机扫描',exact:true}).click();
   await panel.getByText('本机快照已建立，等待运行范围与费用授权',{exact:true}).waitFor();
   assert.equal(fs.readFileSync(path.join(fixture.local_project,'module.py'),'utf8'),'value = 1\n');
  }
  async function run(){
   await panel.getByRole('button',{name:'查看运行范围和费用',exact:true}).click();
   assert.equal(await panel.getByRole('checkbox',{name:/确认上述修复目标/}).isChecked(),false);
   assert.equal(await panel.getByRole('checkbox',{name:/允许将上述文件/}).isChecked(),false);
   await panel.getByRole('checkbox',{name:/确认上述修复目标/}).check();
   await panel.getByRole('checkbox',{name:/允许将上述文件/}).check();
   await panel.getByRole('button',{name:'确认范围与费用并开始修复',exact:true}).click();
  }
  async function reviewed(){
   // This observes a whole fixed multi-operation run (two LPAC jobs plus
   // journalled model/tools), not one UI action or the 30 s native job limit.
   // Fail immediately on a terminal failure; never turn a timeout into a pass.
   await panel.getByText(/候选修改已通过列出的原有测试，等待审阅|任务状态：(needs_verification|execution_failed|source_conflict|budget_exhausted|verification_failed|cancelled)/)
    .first().waitFor({timeout:120000});
   assert.equal(await panel.getByText('候选修改已通过列出的原有测试，等待审阅',{exact:true}).isVisible(),true,await panel.innerText());
  }
  async function recovery(){await panel.getByRole('button',{name:'核实中断与恢复事实',exact:true}).click();
   await panel.getByText(/本机执行清理：已核实/).waitFor();
   await panel.getByRole('checkbox',{name:/允许清理已核实身份/}).check();
   await panel.getByRole('button',{name:'核对已入账候选并恢复审阅',exact:true}).click();await reviewed();}
  await open();await intake('B clarify original defect');await run();
  await panel.getByText('任务状态：needs_clarification',{exact:true}).waitFor({timeout:120000});
  await panel.getByLabel('补充目标或回答澄清问题',{exact:true}).fill('原测试要求两个值都为 2，测试保持不变。');
  await panel.getByRole('checkbox',{name:/明确追加一份有限额度/}).check();
  await panel.getByRole('button',{name:'重新评估范围、累计预算和澄清',exact:true}).click();
  await panel.getByText(/这是新授权。追加费用上限 1.00 USD/).waitFor();
  await panel.getByRole('checkbox',{name:/确认上述修复目标/}).check();await panel.getByRole('checkbox',{name:/允许将上述文件/}).check();
  await panel.getByRole('button',{name:'确认范围与费用并开始修复',exact:true}).click();await reviewed();
  checks.push('clarification-explicit-renewal-old-consumption-retained');
  await panel.getByText(/当前上下文模式：项目静态索引/).waitFor();
  assert((await panel.innerText()).includes('索引状态：indexed'));
  checks.push('C-native-static-index-rebuilt-and-current-source-meter-visible');
  await command('restart','BACKEND_RESTARTED');await open();
  await panel.getByText('任务状态：needs_authorization',{exact:true}).waitFor();await recovery();
  checks.push('restart-no-automatic-execution-explicit-source-recheck-review');
  await panel.getByRole('button',{name:'查看候选差异并单独确认保存',exact:true}).click();
  await panel.getByRole('button',{name:'拒绝本次保存',exact:true}).click();
  assert.equal(fs.readFileSync(path.join(fixture.local_project,'module.py'),'utf8'),'value = 1\n');
  await panel.getByRole('button',{name:'查看候选差异并单独确认保存',exact:true}).click();
  await panel.getByRole('checkbox',{name:/我已审阅具体差异/}).check();
  await panel.getByRole('button',{name:'按已审阅差异保存到原项目',exact:true}).click();
  await panel.getByText('任务状态：saved',{exact:true}).waitFor();
  assert.equal(fs.readFileSync(path.join(fixture.local_project,'module.py'),'utf8'),'value = 2\n');
  checks.push('independent-review-refusal-zero-write-affirmative-save');
  await panel.getByRole('button',{name:'查看审批统计',exact:true}).click();await panel.getByText(/synthetic：批准/).waitFor();
  const stats=await panel.innerText();assert(stats.includes('拒绝 1'));checks.push('deduplicated-approval-denial-statistics');
  const incidentSelect=panel.getByLabel('事故关联审批');
  const approved=await incidentSelect.locator('option').evaluateAll(options=>options.find(o=>o.textContent.startsWith('scope'))?.value);
  assert(approved);await incidentSelect.selectOption(approved);
  await panel.getByLabel('人工事故说明').fill('B fixture manual observation, no real incident');
  const incidentResponse=page.waitForResponse(response=>response.url().endsWith('/approval-incident'));
  await panel.getByRole('button',{name:'记录人工事故',exact:true}).click();
  assert.equal((await incidentResponse).status(),200);await panel.getByText(/事故 1/).first().waitFor();
  checks.push('trusted-user-incident-linked-to-approved-card-synthetic-only');
  await panel.getByRole('checkbox',{name:/证据导出包含私密源码/}).check();
  const downloadPromise=page.waitForEvent('download');await panel.getByRole('button',{name:'导出可离线核验的证据包',exact:true}).click();
  const download=await downloadPromise;const bundle=path.join(output,'bundle.json');await download.saveAs(bundle);
  const verification=spawnSync(python,[path.join(repo,'backend/tools/verify_repository_evidence.py'),bundle],{cwd:repo,encoding:'utf8'});
  assert.equal(verification.status,0,verification.stdout+verification.stderr);checks.push('authorized-full-export-independent-cli-verifier');
  await page.screenshot({path:path.join(output,'saved-and-metrics.png'),fullPage:true});
  await command('reset-b','B_RESET');await page.evaluate(()=>localStorage.clear());await open();
  await intake('B partial save fixture');
  await panel.getByRole('button',{name:'查看运行范围和费用',exact:true}).click();
  await panel.getByRole('checkbox',{name:/确认上述修复目标/}).check();
  await panel.getByText('Rom 项目上下文（静态索引）',{exact:true}).click();
  await page.getByText('目录模式（按需读取）',{exact:true}).click();
  assert.equal(await panel.getByRole('button',{name:'确认范围与费用并开始修复',exact:true}).count(),0);
  checks.push('C-mode-change-invalidates-preview-and-consent');
  await run();await reviewed();await panel.getByText(/当前上下文模式：目录/).waitFor();
  await command('partial-b','B_PARTIAL_READY');
  await panel.getByRole('button',{name:'查看候选差异并单独确认保存',exact:true}).click();
  await panel.getByRole('checkbox',{name:/我已审阅具体差异/}).check();await panel.getByRole('button',{name:'按已审阅差异保存到原项目',exact:true}).click();
  await panel.getByText('任务状态：publish_interrupted',{exact:true}).waitFor();
  assert.equal(fs.readFileSync(path.join(fixture.local_project,'module.py'),'utf8'),'value = 2\n');
  assert.equal(fs.readFileSync(path.join(fixture.local_project,'other.py'),'utf8'),'value = 1\n');
  await panel.getByRole('button',{name:'查看逐文件记录与备份恢复条件',exact:true}).click();
  await panel.getByText('module.py：written_verified',{exact:true}).waitFor();await panel.getByText('other.py：unknown',{exact:true}).waitFor();
  await panel.getByRole('checkbox',{name:'确认恢复本任务备份及原修改时间',exact:true}).check();
  const restoreResponse=page.waitForResponse(response=>response.url().endsWith('/restore')&&response.request().method()==='POST');
  await panel.getByRole('button',{name:'按核实条件恢复备份',exact:true}).click();
  const restored=await (await restoreResponse).json();assert.equal(restored.data.restored,true);
  assert.equal(fs.readFileSync(path.join(fixture.local_project,'module.py'),'utf8'),'value = 1\n');
  await recovery();checks.push('partial-save-real-file-effects-separated-restore-review');
  await page.screenshot({path:path.join(output,'partial-restored.png'),fullPage:true});
  await command('restart','BACKEND_RESTARTED');await command('range-b','B_RANGE_READY');await open();
  await panel.getByText('任务状态：needs_authorization',{exact:true}).waitFor();
  await intake('B linked new scope',true);await run();await reviewed();
  assert.equal(fs.readFileSync(path.join(fixture.local_project,'module.py'),'utf8'),'value = 1\n');
  checks.push('new-local-range-explicit-linked-intake-shared-root-budget');
  assert.deepEqual(errors,[]);fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({passed:true,model:'SCRIPTED_TEST_ONLY',
    cloud_calls:0,browser:await browser.version(),checks,pageErrors:errors},null,2));console.log(JSON.stringify({passed:true,checks,pageErrors:errors}));
 }catch(error){fs.writeFileSync(path.join(output,'browser-diagnostics.json'),JSON.stringify({pageErrors:errors,checks,...browserDiagnostics},null,2));
    console.error('B_BROWSER_DIAGNOSTICS',JSON.stringify({pageErrors:errors,checks,...browserDiagnostics}));
    await command('diagnostics','B_DIAGNOSTICS_REQUESTED');
    if(browser){const pages=browser.contexts()[0]?.pages();if(pages?.[0]){await pages[0].screenshot({path:path.join(output,'failure.png'),fullPage:true});
    fs.writeFileSync(path.join(output,'failure.txt'),await pages[0].locator('body').innerText());}}throw error;}
 finally{if(browser)await browser.close();child.stdin.write('quit\n');child.stdin.end();await new Promise(resolve=>child.once('exit',resolve));}
})().catch(error=>{console.error(error);process.exitCode=1;});
