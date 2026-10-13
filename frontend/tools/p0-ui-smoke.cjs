// Real built UI + isolated real backend. Only model/RSS responses are fixtures.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');

const repo = path.resolve(__dirname, '../..');
const output = path.join(repo, 'validation');
fs.mkdirSync(output, { recursive: true });
const python = process.env.P0_PYTHON || path.join(repo, '.venv', 'Scripts', 'python.exe');

(async () => {
  const child = spawn(python, [path.join(repo, 'backend/tools/serve_p0_ui_fixture.py')], {
    cwd: repo, env: { ...process.env, PYTHONUTF8: '1' }, stdio: ['pipe', 'pipe', 'inherit'],
  });
  const exit = new Promise((resolve, reject) => { child.once('exit', resolve); child.once('error', reject); });
  let browser;
  try {
    const fixture = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('Fixture startup timed out')), 60000);
      const lines = createInterface({ input: child.stdout });
      lines.on('line', line => {
        if (!line.startsWith('{')) return;
        try {
          const value = JSON.parse(line);
          if (value.ui && value.root) { clearTimeout(timer); lines.close(); resolve(value); }
        } catch (error) { clearTimeout(timer); reject(error); }
      });
      exit.then(code => { clearTimeout(timer); reject(new Error(`Fixture exited early: ${code}`)); }, reject);
    });
    const target = path.join(fixture.root, 'ui-project');
    browser = await chromium.launch({ channel: 'msedge', headless: true });
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    page.setDefaultTimeout(30000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    try {
      await page.goto(fixture.ui);
      await page.getByText('P0 隔离验收 · 固定测试模型 · 仅临时数据', { exact: true }).waitFor();
      await page.getByRole('button', { name: '项目工作区', exact: true }).click();
      await page.getByText('本地项目：确认扫描范围', { exact: true }).click();
      const localPanel = page.locator('details').filter({ has: page.getByText('本地项目：确认扫描范围', { exact: true }) });
      await localPanel.getByLabel('项目目录', { exact: true }).fill(fixture.local_project);
      await localPanel.getByLabel('修复目标', { exact: true }).fill('修复现有缺陷');
      await localPanel.getByLabel('允许模型读取的文件', { exact: true }).fill('module.py\ntest_module.py');
      await localPanel.getByLabel('允许修改的业务文件（最多四个）', { exact: true }).fill('module.py');
      await localPanel.getByLabel('原有测试及必须保护的辅助文件', { exact: true }).fill('test_module.py');
      await localPanel.getByLabel('固定测试需要的全部 Python 文件', { exact: true }).fill('module.py\ntest_module.py');
      await localPanel.getByLabel('允许本机读取并监测的文件（包含上述文件）', { exact: true }).fill('module.py\ntest_module.py');
      const localPreviewResponse = page.waitForResponse(response => response.url().endsWith('/repository-projects/prepare-intake'));
      await localPanel.getByRole('button', { name: '查看文件范围', exact: true }).click();
      const localPreview = await (await localPreviewResponse).json();
      assert.equal(localPreview.data.source_bytes_read, 0);
      assert.equal(localPreview.data.inventory.find(row => row.name === '.env').excluded, true);
      assert.equal(await localPanel.getByRole('checkbox').nth(0).isChecked(), false);
      assert.equal(await localPanel.getByRole('checkbox').nth(1).isChecked(), false);
      const scan = localPanel.getByRole('button', { name: '确认并在本机扫描', exact: true });
      assert.equal(await scan.isDisabled(), true);
      await localPanel.getByRole('checkbox').nth(0).check();
      assert.equal(await scan.isDisabled(), true);
      await localPanel.getByRole('checkbox').nth(1).check();
      await scan.click();
      await localPanel.getByText('本机快照已建立，等待运行范围与费用授权', { exact: true }).waitFor();
      assert.equal(fs.readFileSync(path.join(fixture.local_project, 'module.py'), 'utf8'), 'value = 1\n');
      await page.reload();
      await page.getByRole('button', { name: '项目工作区', exact: true }).click();
      await page.getByText('本地项目：确认扫描范围', { exact: true }).click();
      await page.getByText('本机快照已建立，等待运行范围与费用授权', { exact: true }).waitFor();
      const runPreviewResponse = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/run-preview'));
      await localPanel.getByRole('button', { name: '查看运行范围和费用', exact: true }).click();
      const runPreviewResult = await (await runPreviewResponse).json();
      if (runPreviewResult.data) {
        assert.equal(await localPanel.getByRole('checkbox').nth(0).isChecked(), false);
        assert.equal(await localPanel.getByRole('checkbox').nth(1).isChecked(), false);
        assert.equal(await localPanel.getByRole('button', { name: '确认范围与费用并开始修复', exact: true }).isDisabled(), true);
      } else {
        assert.equal(runPreviewResult.detail, 'PRICE_EVIDENCE_EXPIRED');
        await localPanel.getByText('模型费用信息已过期，请先核实费用再授权运行。', { exact: true }).waitFor();
        assert.equal(await localPanel.getByRole('button', { name: '确认范围与费用并开始修复', exact: true }).count(), 0);
      }
      await page.screenshot({ path: path.join(output, 'ui-local-project-intake.png'), fullPage: true });
      await page.getByText('本地项目：确认扫描范围', { exact: true }).click();
      await page.getByText('第三阶段 A：公开项目自主修复验收', { exact: true }).click();
      const previewResponse = page.waitForResponse(response => response.url().endsWith('/repository-evaluations/preview'));
      await page.getByRole('button', { name: '查看本次范围与费用', exact: true }).click();
      const evaluationPreview = await (await previewResponse).json();
      if (evaluationPreview.data) {
        assert.equal(evaluationPreview.data.provider.credential_present, false);
        await page.getByText(/尚未配置模型凭据/).waitFor();
        assert.equal(await page.getByRole('checkbox', { name: '确认上述文件范围、隔离约束和费用上限', exact: true }).isChecked(), false);
        assert.equal(await page.getByRole('checkbox', { name: '允许向 DeepSeek 发送列出的公开源码、任务目标和有界测试结果', exact: true }).isChecked(), false);
        assert.equal(await page.getByRole('button', { name: '确认并开始真实模型验收', exact: true }).isDisabled(), true);
        assert.equal(await page.locator('li').filter({ hasText: /stringcase\.py（可修改，4609 字节）/ }).count(), 1);
      } else {
        assert.equal(evaluationPreview.detail, 'PRICE_EVIDENCE_EXPIRED');
        await page.getByText('PRICE_EVIDENCE_EXPIRED', { exact: true }).waitFor();
        assert.equal(await page.getByRole('button', { name: '确认并开始真实模型验收', exact: true }).count(), 0);
      }
      await page.screenshot({ path: path.join(output, 'ui-repository-evaluation.png'), fullPage: true });
      await page.getByText('第三阶段 A：公开项目自主修复验收', { exact: true }).click();
      await page.getByRole('textbox', { name: '开发目标', exact: true }).fill('P0 counter UI acceptance');
      await page.getByRole('textbox', { name: '项目目录', exact: true }).fill(target);
      await page.getByRole('button', { name: '检查范围，生成方案 →', exact: true }).click();
      const start = page.getByRole('button', { name: '开始开发 →', exact: true });
      await start.waitFor();
      assert.equal(await start.isDisabled(), true);
      assert.equal(fs.existsSync(target), false);
      await page.getByRole('checkbox', { name: /确认文件范围/ }).check();
      await start.click();
      await page.getByRole('button', { name: '预览', exact: true }).click();
      const frame = page.frameLocator('iframe[title="项目受限预览"]');
      await frame.getByRole('button', { name: 'Add', exact: true }).click();
      assert.equal(await frame.locator('#count').innerText(), '1');
      // Regression: reloading the same revision must reload its document and readiness signal.
      await page.getByRole('button', { name: '重新加载', exact: true }).click();
      await frame.locator('#count').filter({ hasText: /^0$/ }).waitFor();
      await frame.getByRole('button', { name: 'Add', exact: true }).click();
      assert.equal(await frame.locator('#count').innerText(), '1');
      assert.equal(fs.existsSync(target), false);
      await page.screenshot({ path: path.join(output, 'ui-preview.png'), fullPage: true });
      await page.getByRole('button', { name: '确认预览符合要求', exact: true }).click();
      const save = page.getByRole('button', { name: '确认保存', exact: true });
      await save.waitFor();
      assert.equal(await save.isDisabled(), true);
      await page.getByRole('button', { name: '代码差异', exact: true }).click();
      assert.match(await page.getByLabel('文件代码差异').innerText(), /P0 counter/);
      await page.getByRole('checkbox', { name: /已审阅代码差异/ }).check();
      await save.click();
      await page.getByText('✓ 已保存到', { exact: false }).waitFor();
      const saved = fs.readFileSync(path.join(target, 'index.html'), 'utf8');
      assert.match(saved, /P0 counter/);
      await page.screenshot({ path: path.join(output, 'ui-saved.png'), fullPage: true });
      await page.reload();
      await page.getByRole('button', { name: '项目工作区', exact: true }).click();
      await page.getByText('✓ 已保存到', { exact: false }).waitFor();
      await page.getByRole('button', { name: '删除历史', exact: true }).click();
      await page.getByRole('button', { name: '删除历史记录', exact: true }).click();
      await page.getByRole('textbox', { name: '开发目标', exact: true }).waitFor();
      assert.equal(fs.readFileSync(path.join(target, 'index.html'), 'utf8'), saved);
      await page.getByRole('button', { name: '收起编程工作区', exact: true }).click();
      await page.getByRole('button', { name: /执行引擎 本机受控操作/ }).click();
      await page.getByRole('button', { name: /授权联网 \/ 搜索/ }).click();
      const search = page.getByRole('button', { name: '确认关键词并搜索', exact: true });
      await search.waitFor();
      assert.equal(await search.isDisabled(), true);
      await page.getByRole('textbox', { name: '公开搜索关键词', exact: true }).fill('P0 public fixture');
      await page.getByRole('checkbox', { name: '我确认搜索服务和关键词，允许公开联网检索', exact: true }).check();
      await page.getByRole('button', { name: '授权联网（仅公开搜索）', exact: true }).click();
      await search.click();
      await page.getByRole('link', { name: 'P0 public source fixture', exact: true }).waitFor();
      await page.screenshot({ path: path.join(output, 'ui-search.png'), fullPage: true });
      await page.getByRole('button', { name: '撤销授权', exact: true }).click();
      await page.getByText('未授权或已过期', { exact: true }).waitFor();
      assert.equal(await search.isDisabled(), true);
      assert.deepEqual(errors, []);
      const result = { result: 'passed', browser: await browser.version(),
        checks: ['local-project-consent-snapshot-reload', 'evaluation-no-implicit-consent', 'approval-required', 'interactive-preview', 'same-revision-reload', 'no-write-before-save',
          'diff-review', 'save', 'page-reload', 'history-delete-preserves-files', 'search-consent', 'search-result', 'revoke'],
        externalModel: 'fixture', externalSearch: 'fixture', pageErrors: errors };
      fs.writeFileSync(path.join(output, 'ui-result.json'), JSON.stringify(result, null, 2));
      console.log(JSON.stringify(result));
    } catch (error) {
      console.error(await page.locator('body').innerText());
      await page.screenshot({ path: path.join(output, 'ui-failure.png'), fullPage: true });
      throw error;
    }
  } finally {
    if (browser) await browser.close();
    child.stdin.end('quit\n');
    const timeout = setTimeout(() => child.kill(), 20000);
    try { assert.equal(await exit, 0, 'Fixture must cleanly stop its backend and workers'); }
    finally { clearTimeout(timeout); }
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
