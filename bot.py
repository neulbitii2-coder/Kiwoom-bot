import os, time, datetime, requests



# ===== 설정 =====

DRY_RUN        = False

MAX_SHARES     = 9999999     # KRX 정규장 (사용자 검증 완료)

NXT_MAX_SHARES = 9999999           # ★ NXT(장외)는 venue가 새거라 1주부터 — 체결 확인 후 9999999로

AMT_CONST      = 3_000_000   # 이격도 1% = 300만 (적정매수금액)

BUY_CVD_MIN    = 500         # 매수 게이트 CVD(억). 정규장=실시간, NXT=전일(동결) CVD 기준.

REBAL_STEP     = 0.4         # 리밸런싱 최소 이격도변화(%) — churn 방지

MAX_AGE_SEC    = 1800        # 정규장 데이터 신선도(전일/멈춤 방지)

NXT_SLIP       = 0.003       # NXT 지정가 마커블리밋 캡 0.3% (체결 보장 + 슬립 제한)

POLL_SEC       = 20

STOP_FILE      = r"C:\kiwoom-bot\STOP.txt"

DASHBOARD      = "https://jongga-dashboard.vercel.app/api/cvd"

HOST           = "https://api.kiwoom.com"

# ===============



APP_KEY=os.environ["KIWOOM_APP_KEY"]; APP_SECRET=os.environ["KIWOOM_APP_SECRET"]

H={"Content-Type":"application/json;charset=UTF-8"}

last_dev={}; max_held={}; blocked={}



def kst(): return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)+datetime.timedelta(hours=9)

def to_kst(ms): return datetime.datetime.fromtimestamp(ms/1000, datetime.timezone.utc).replace(tzinfo=None)+datetime.timedelta(hours=9)



def token():

    d=requests.post(HOST+"/oauth2/token",headers=H,json={"grant_type":"client_credentials","appkey":APP_KEY,"secretkey":APP_SECRET}).json()

    if not d.get("token"): raise SystemExit("토큰 실패: "+str(d.get("return_msg")))

    return d["token"]



# 호가단위(틱) 정렬 — 지정가 거부 방지

def _tk(p):

    p=int(p)

    if p<2000: return 1

    if p<5000: return 5

    if p<20000: return 10

    if p<50000: return 50

    if p<200000: return 100

    if p<500000: return 500

    return 1000

def tick_up(p): t=_tk(p); p=int(p); r=p%t; return p+(t-r) if r else p

def tick_dn(p): t=_tk(p); p=int(p); return p-(p%t)



def order(tok, api, code, qty, venue="KRX", px=0):
    side = "매수" if api == "kt10000" else "매도"
    uv = str(int(px)) if px else ""
    
    target_code = f"{code}_NX" if venue == "NXT" else code
    ttp = 0 if venue == "NXT" else "1" 
    
    tag = f"@{uv}" if uv else "@시장"
    if DRY_RUN: print(f"   [모의] {venue} {side} {target_code} {qty}주 {tag}"); return True
    
    d = requests.post(
        HOST + "/api/dostk/ordr", 
        headers={**H, "authorization": f"Bearer {tok}", "api-id": api, "cont-yn": "N", "next-key": ""},
        json={
            "dmst_stex_tp": venue,
            "stk_cd": target_code,
            "ord_qty": str(qty),
            "ord_uv": uv,
            "trde_tp": ttp,
            "cond_uv": ""
        }
    ).json()
    
    rc = str(d.get("return_code"))
    msg = str(d.get("return_msg"))
    print(f"   [실주문] {venue} {side} {target_code} {qty}주 {tag} → {rc} {msg}")
    
    return rc == "0"



def holdings(tok):

    d=requests.post(HOST+"/api/dostk/acnt",headers={**H,"authorization":f"Bearer {tok}","api-id":"kt00005","cont-yn":"N","next-key":""},json={"dmst_stex_tp":"KRX"}).json()

    return {(s.get("stk_cd")or"").lstrip("A"):int(s.get("cur_qty")or 0) for s in (d.get("stk_cntr_remn")or[]) if int(s.get("cur_qty")or 0)>0}



def fresh(it):   # 정규장 신선도: 마지막 데이터가 오늘 + MAX_AGE_SEC 이내

    ht=it.get("histT") or []

    if not ht: return False

    t=to_kst(ht[-1]); now=kst()

    return t.date()==now.date() and (now-t).total_seconds()<=MAX_AGE_SEC



def signals():

    try: return [it for it in (requests.get(DASHBOARD,timeout=10).json().get("items") or []) if str(it.get("ticker","")).isdigit() and len(str(it.get("ticker")))==6]

    except Exception as e: print("신호 실패:",e); return []



def process(tok, holds, it, venue, extended):

    code=str(it["ticker"]); price=float(it.get("price")or 0); vwap=float(it.get("vwap")or 0); cvd=float(it.get("cvd")or 0)/1e8

    if price<=0 or vwap<=0: return

    if blocked.get(code,0)>time.time(): return        # 주문거부 쿨다운 중(증거금부족 등 도배 방지)

    # 신선도: 정규장=histT(오늘+30분), 장외=afterMarket(실시간 NXT가 있을 때만)

    if extended:

        if not it.get("afterMarket"): return        # 실시간 NXT가 없으면 매매X

    else:

        if not fresh(it):

            if holds.get(code,0)>0: print(f"⏸ {code} 데이터 신선X — 보류(전일/지연)")

            return

    cap = NXT_MAX_SHARES if extended else MAX_SHARES

    held = holds.get(code,0)

    max_held[code] = 0 if held==0 else max(max_held.get(code,0), held)

    dev = (vwap-price)/vwap*100                        # +면 VWAP아래(과대낙폭/매수)

    if dev>0:

        if cvd>=BUY_CVD_MIN:                            # 정규장·NXT 공통: (NXT는 전일 동결)CVD 500억 이상만

            target = min(max(held, int(dev*AMT_CONST//price)), cap)

        else:

            target = 0                                 # CVD 500억 미만 → 매수X / 보유시 청산

    else:                                              # VWAP 위 → 분할익절

        sell_amt = int(abs(dev)*AMT_CONST//price)

        target = max(0, max_held.get(code,0)-sell_amt)

    bpx = tick_up(price*(1+NXT_SLIP)) if extended else 0   # NXT 매수 마커블리밋

    spx = tick_dn(price*(1-NXT_SLIP)) if extended else 0   # NXT 매도 마커블리밋

    if target==0 and held>0:

        why = "CVD이탈" if (dev>0 and not extended) else "VWAP위익절"

        print(f"📤 {venue} {code} 전량청산 {held}주 ({why} | {dev:.2f}%)")

        order(tok,"kt10001",code,held,venue,spx); last_dev[code]=0; max_held[code]=0

    elif target>held and dev>0 and abs(dev-last_dev.get(code,0))>=REBAL_STEP:

        q=target-held; extra=f"{'과대낙폭|' if extended else ''}CVD {cvd:.0f}억"

        print(f"🟢 {venue} {code} {dev:.2f}% 매수 +{q}주 ({extra})")

        last_dev[code]=dev

        if not order(tok,"kt10000",code,q,venue,bpx):

            blocked[code]=time.time()+300; print(f"⛔ {code} 주문거부 — 5분 쿨다운(증거금부족 등)")

    elif target<held and abs(dev-last_dev.get(code,0))>=REBAL_STEP:

        q=held-target

        print(f"🔵 {venue} {code} VWAP위 {abs(dev):.2f}% 분할익절 -{q}주")

        order(tok,"kt10001",code,q,venue,spx); last_dev[code]=dev



def run():

    tok=token(); t0=time.time(); dump_date=None

    print(f"✅ 토큰 OK | {'🟡 DRY_RUN' if DRY_RUN else '🔴 실거래!'} | KRX {MAX_SHARES} / NXT {NXT_MAX_SHARES} | 시작 {kst():%H:%M}")

    while True:

        if os.path.exists(STOP_FILE): print("🛑 STOP 감지 — 정지"); break

        if time.time()-t0>12*3600: tok=token(); t0=time.time()

        hm=kst().hour*100+kst().minute; today=kst().date()



        # 익일 9시 시초가 전량청산 (밤새 보유분, KRX 시장가) — 하루 한 번, 청산만 하고 사이클 종료

        if 900<=hm<=903 and dump_date!=today:

            for code,q in holdings(tok).items():

                if q>0:

                    print(f"🌅 {code} 익일 9시 시초가 전량청산 {q}주"); order(tok,"kt10001",code,q,"KRX",0)

                    max_held[code]=0; last_dev[code]=0

            dump_date=today

            time.sleep(POLL_SEC); continue



        if 800<=hm<850:                         # NXT 프리장 (지정가, 과대낙폭)

            holds=holdings(tok)

            for it in signals(): process(tok,holds,it,"NXT",True)

        elif 900<=hm<=1530:                     # KRX 정규장 (CVD+신선도, 시장가)

            holds=holdings(tok)

            for it in signals(): process(tok,holds,it,"KRX",False)

        elif 1531<=hm<=2000:                    # NXT 애프터장 (지정가, 과대낙폭)

            holds=holdings(tok)

            for it in signals(): process(tok,holds,it,"NXT",True)



        time.sleep(POLL_SEC)



if __name__=="__main__": run()
