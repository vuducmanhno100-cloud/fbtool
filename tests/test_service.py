import os, sys, tempfile, zipfile, asyncio
TMP = tempfile.mkdtemp(); os.environ["APPDATA"] = TMP; os.environ["HOME"]=TMP
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
from fbtool import config; config.ensure_dirs(); config.load()
from fbtool.core import runtime as rtm, browser as br, db
from fbtool.core.service import ServiceError
rtm.ensure_browser = lambda: ("/fake", False)
async def start_account(self, acc, create_profile=False): self._contexts[acc]=object()
async def stop_account(self, acc, reason=""): self._contexts.pop(acc, None)
br.BrowserManager.start_account = start_account; br.BrowserManager.stop_account = stop_account
from fbtool import winutil; winutil.desktop_dir = lambda: TMP
rt = rtm.CoreRuntime(); rt.start(); s = rt.service
import time
for _ in range(50):
    if rt.phase=="ready": break
    time.sleep(0.1)
def call(c): return rt.submit(c).result(10)
new = call(s.add_account("Tài khoản phụ", "https://www.facebook.com/abc")); assert new == "acc4", new
row = [a for a in s.accounts() if a["account"]==new][0]; assert row["status"]=="no_profile" and row["label"]=="Tài khoản phụ"
for bad in [s.add_account("x","http://evil.com"),
            s.save_settings(new, "", True, 10, 0, ["me"], ""), s.create_job(new,"https://www.facebook.com/p/1","hi"),
            s.create_job("acc1","https://evil.com/?facebook.com","hi"), s.fix("nope")]:
    try: call(bad); raise SystemExit("phải lỗi")
    except ServiceError as e: print("OK chặn:", e)
call(s.save_settings(new, "Tên mới", False, 60, 30, ["me","support","zzz"], ""))
hc = config.health_config(new); assert hc["interval_minutes"]==60 and hc["steps"]==["me","support"] and not hc["enabled"]
assert s.label(new) == "Tên mới"
db.update_acc("acc1", status="healthy", disabled=0); os.makedirs(os.path.join(config.PROFILES_DIR,"acc1"), exist_ok=True)
r = call(s.create_jobs(["acc1", new], "https://www.facebook.com/p/9", "xin chào"))
assert [a for a,_ in r["created"]]==["acc1"] and [a for a,_ in r["errors"]]==[new], r
r2 = call(s.create_jobs(["acc1", "acc1"], "https://www.facebook.com/p/10", "hi")); assert len(r2["created"])==1 and r2["duplicates"], r2
print("OK gửi nhiều acc: tạo", r["created"], "| lỗi:", r["errors"][0][1], "| trùng:", r2["duplicates"][0][1])
call(s.delete_account(new, keep_profile=False)); assert new not in config.accounts()
print("OK add/settings/delete; system:", s.system()["phase"])
rt.stop(); print("OK stop")
