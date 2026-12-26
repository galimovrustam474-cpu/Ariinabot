p['target_hit_at_'+k]=(any(r['h']>=p['target'] for r in needed) if d>0 else any(r['l']<=p['target'] for r in needed) if d<0 else False)
    state['predictions']=state['predictions'][-1000:]
    recompute_stats(state)


def telegram(msg):
    if DRY: print(msg); return True
    if not TOKEN or not CHAT: raise RuntimeError('Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID')
    for i in range(0,len(msg),3900):
        result=http_json('https://api.telegram.org/bot'+TOKEN+'/sendMessage',{'chat_id':CHAT,'text':msg[i:i+3900]},form=True)
        if not result.get('ok'): return False
    return True


def main():
    r15=fetch_candles('15m',900,130)
    r1=fetch_candles('1h',3600)
    r4=fetch_candles('4h',14400)
    rd=fetch_candles('1d',86400)
    state,sha=load_state(); evaluate(state,r15)
    msg,direction,strong,bar_end,price,target=report(r15,r1,r4,rd)
    if time.time()-bar_end>MAX_AGE:
        print('Stale analysis; no Telegram message'); save_state(state,sha); return
    for minutes in (30,60):
        s=state['stats'].get(str(minutes),{})
        msg+=f"\nИстория {minutes}м: направления {s.get('correct',0)}/{s.get('total',0)}; касания цели {s.get('target_hit',0)}/{s.get('target_total',0)}"
    slot=bar_end//1800
    due=state['last_regular_slot']!=slot
    alert=strong and not due
    key=('manual:' if MANUAL else 'regular:' if due else 'alert:')+str(bar_end)
    send_now=MANUAL or ((due or alert) and key not in state['sent'])
    if not any(p.get('t')==bar_end for p in state['predictions']):
        state['predictions'].append({'t':bar_end,'price':price,'target':target,'direction':direction})
    cutoff=time.time()-3*86400
    state['sent']={k:v for k,v in state['sent'].items() if isinstance(v,(int,float)) and v>=cutoff}
    if send_now:
        prefix='РУЧНОЙ ЗАПУСК\n' if MANUAL else '⚠ ВНЕОЧЕРЕДНОЙ ПАТТЕРН\n' if alert else ''
        try: ok=telegram(prefix+msg)
        except Exception as e:
            print('Telegram error:',e); ok=False
        if ok:
            state['sent'][key]=int(time.time())
            if due and not MANUAL: state['last_regular_slot']=slot
    save_state(state,sha)
    if not send_now: print('Analysis complete; notification not due')

if __name__=='__main__': main()
