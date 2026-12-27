"""Optional real-browser smoke test. Run from project root, requires Playwright and Chromium."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, 'QINGHE_DB_PATH':str(Path(tmp)/'web.sqlite3'),'QINGHE_MODEL_URL':'','QINGHE_NOTIFICATION_URL':'','QINGHE_INBOX_DIR':''}
        server = subprocess.Popen([sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8765'],
                                  cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        try:
            for _ in range(80):
                try:
                    with urlopen('http://127.0.0.1:8765/health',timeout=1) as r:
                        if r.status == 200: break
                except OSError:
                    time.sleep(.25)
            else:
                raise RuntimeError('Uvicorn did not become healthy')
            with sync_playwright() as p:
                chromium = os.environ.get('CHROMIUM_PATH')
                if not chromium and not Path(p.chromium.executable_path).is_file():
                    chromium = shutil.which('chromium') or shutil.which('google-chrome')
                args = {'executable_path':chromium} if chromium else {}
                browser=p.chromium.launch(headless=True, args=['--no-sandbox','--no-proxy-server'], **args)
                page=browser.new_page(viewport={'width':1440,'height':1020}, accept_downloads=True)
                errors=[]
                page.on('pageerror',lambda err:errors.append(str(err)))
                page.goto('http://127.0.0.1:8765')

                def login(role):
                    page.select_option('#login-user',role)
                    page.fill('#login-password',f'QH-{role}-2026')
                    page.click('#login-form button')
                    expect(page.locator('#identity')).to_contain_text(role)
                    expect(page.locator('#stat-datasets')).not_to_have_text('–')

                def logout():
                    page.click('#logout')
                    expect(page.locator('#login-panel')).to_be_visible()

                login('forecaster')
                page.click('[data-target="data"]')
                page.set_input_files('#file-input',str(ROOT/'tests/data/event1_缺测.csv'))
                page.click('#upload-form button[type="submit"]')
                expect(page.locator('#notice')).to_contain_text('拒绝入库')
                page.locator('[data-ingestion]').first.click()
                expect(page.locator('#issues-detail')).to_contain_text('缺测')
                page.click('[data-target="forecast"]')
                # Select the event4 item by displayed label, not insertion order.
                opts=page.locator('#forecast-dataset option').all_text_contents()
                label=next(x for x in opts if x.startswith('event4 '))
                page.select_option('#forecast-dataset',label=label)
                page.click('#forecast-form button')
                expect(page.locator('#metrics')).to_contain_text('0.998976')
                page.click('[data-target="warnings"]')
                expect(page.locator('#warnings-table')).to_contain_text('event4')
                expect(page.locator('#warnings-table')).to_contain_text('关注')
                page.locator('[data-read-warning]').first.click()
                expect(page.locator('#warnings-table')).to_contain_text('已读')
                page.click('[data-target="ensemble"]')
                page.click('#ensemble-form button[type="submit"]')
                expect(page.locator('#ensemble-caption')).to_contain_text('20 个成员')
                expect(page.locator('#ensemble-metrics')).to_contain_text('283.565')
                page.click('#ensemble-replay')
                expect(page.locator('#ensemble-feedback')).to_contain_text('集合复算一致')
                if os.environ.get('SCREENSHOT_DIR'):
                    folder=Path(os.environ['SCREENSHOT_DIR']);folder.mkdir(parents=True,exist_ok=True)
                    page.screenshot(path=str(folder/'ensemble.png'),full_page=True)
                page.click('[data-target="correction"]')
                page.click('#correction-form button[type="submit"]')
                expect(page.locator('#correction-caption')).to_contain_text('12 / 40')
                page.click('#advance-form button[type="submit"]')
                expect(page.locator('#correction-caption')).to_contain_text('13 / 40')
                page.click('#correction-replay')
                expect(page.locator('#correction-feedback')).to_contain_text('校正复算一致')
                if os.environ.get('SCREENSHOT_DIR'):
                    page.screenshot(path=str(Path(os.environ['SCREENSHOT_DIR'])/'correction.png'),full_page=True)
                page.click('[data-target="forecast"]')
                page.click('#submit-run')
                expect(page.locator('#current-run-caption')).to_contain_text('待审核')
                expect(page.locator('#sign-run')).to_be_disabled()
                logout()
                login('reviewer')
                page.locator('#recent-runs [data-run]').first.click()
                expect(page.locator('#current-run-caption')).to_contain_text('待审核')
                page.fill('#review-note','审核通过')
                page.click('#sign-run')
                expect(page.locator('#current-run-caption')).to_contain_text('已签发')
                with page.expect_download() as dl:
                    page.click('#export-run')
                assert dl.value.suggested_filename.endswith('.csv')
                page.click('#replay-run')
                expect(page.locator('#run-feedback')).to_contain_text('复算一致')
                if os.environ.get('SCREENSHOT_DIR'):
                    folder=Path(os.environ['SCREENSHOT_DIR']);folder.mkdir(parents=True,exist_ok=True)
                    page.screenshot(path=str(folder/'forecast.png'),full_page=True)
                logout()
                login('admin')
                page.click('[data-target="quality"]')
                expect(page.locator('#arrival-report')).to_contain_text('青岭')
                expect(page.locator('#delivery-status')).to_contain_text('issued_product')
                page.click('#quality-run')
                expect(page.locator('#quality-alerts')).to_contain_text('ingestion:')
                page.locator('.quality-ack').first.click()
                expect(page.locator('#quality-alerts')).to_contain_text('admin')
                if os.environ.get('SCREENSHOT_DIR'):
                    page.screenshot(path=str(Path(os.environ['SCREENSHOT_DIR'])/'quality.png'),full_page=True)
                page.click('[data-target="parameters"]')
                page.fill('#scenario-name','浏览器试验方案')
                page.select_option('#change-param','X')
                page.fill('#change-value','0.17')
                page.click('#param-form button[type="submit"]')
                expect(page.locator('#parameters-table')).to_contain_text('浏览器试验方案')
                page.click('[data-target="model-admin"]')
                page.fill('#model-name','浏览器候选版本')
                # The model page loads its parameter options asynchronously.
                candidate_parameter = page.locator('#model-param option').filter(
                    has_text='浏览器试验方案'
                )
                expect(candidate_parameter).to_have_count(1)
                page.select_option('#model-param', value=candidate_parameter.get_attribute('value'))
                page.click('#model-register button')
                expect(page.locator('#model-list')).to_contain_text('浏览器候选版本')
                page.select_option('#model-candidate',label='浏览器候选版本')
                page.fill('#model-percent','100')
                page.click('#model-rollout-form button')
                expect(page.locator('#notice')).to_contain_text('发布配置已保存')
                if os.environ.get('SCREENSHOT_DIR'):
                    page.screenshot(path=str(Path(os.environ['SCREENSHOT_DIR'])/'model-rollout.png'),full_page=True)
                page.select_option('#model-candidate',value='')
                page.fill('#model-percent','0')
                page.click('#model-rollout-form button')
                expect(page.locator('#notice')).to_contain_text('发布配置已保存')
                page.click('[data-target="parameters"]')
                page.on('dialog',lambda d:d.accept())
                page.locator('[data-archive]').first.click()
                expect(page.locator('#parameters-table')).to_contain_text('已归档')
                logout()
                login('viewer')
                page.click('[data-target="forecast"]')
                expect(page.locator('#forecast-form button')).to_be_disabled()
                assert not errors, errors
                browser.close()
                print('Browser smoke: PASS (login, QC, run, submit, review, export, replay, archive, read-only, warnings, ensemble, correction, UC4 rollout, UC5 inspection, arrival report, delivery status)')
        finally:
            server.terminate()
            try:server.wait(timeout=10)
            except subprocess.TimeoutExpired:server.kill()


if __name__=='__main__':
    main()
