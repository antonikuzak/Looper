import sys, os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import URL, FIX, OUT, CHROME
from playwright.sync_api import sync_playwright
import base64, math, struct, subprocess, wave
import numpy as np
# 12 tonacji (karta Tempo i tonacja): pętla gra po kole kwintowym, każda tonacja jak najbliżej oryginału
# (−6…+5 półtonów, tryton w dół). Sprawdzamy: napisy w pasku, prawdziwy dźwięk (sinus 440 Hz, wysokość mówi,
# która tonacja gra), zmianę tonacji dokładnie na końcu przejścia pętli, ∞ + Następna/Poprzednia, w lewo,
# pauzę, Zakończ, zapis tonacji nagrania w sesji i eksport MP3 jednego koła.
SR = 48000
SINE = '/tmp/looper-sine440.wav'
if not os.path.exists(SINE):
    n = SR * 4
    out = [int(9000 * math.sin(2 * math.pi * 440 * i / SR)) for i in range(n)]
    with wave.open(SINE, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(struct.pack('<%dh' % n, *out))
RIGHT = [0, -5, 2, -3, 4, -1, -6, 1, -4, 3, -2, 5]
NAMES_R = ['C', 'G', 'D', 'A', 'E', 'H', 'Fis', 'Des', 'As', 'Es', 'B', 'F']

TAP = """
(() => {
  const orig = AudioNode.prototype.connect;
  window.__starts = [];
  AudioNode.prototype.connect = function (dest, ...rest) {
    const r = orig.call(this, dest, ...rest);
    if (dest instanceof AudioDestinationNode && !this.context.__tap) {
      const md = this.context.createMediaStreamDestination();
      this.context.__tap = md;
      const rec = new MediaRecorder(md.stream);
      window.__chunks = []; window.__rec = rec;
      rec.ondataavailable = (e) => window.__chunks.push(e.data);
      rec.start();
    }
    if (dest instanceof AudioDestinationNode) orig.call(this, this.context.__tap);
    return r;
  };
  const st = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function (when, off, dur) {
    window.__starts.push({ when, off, loop: this.loop, ls: this.loopStart, le: this.loopEnd, len: this.buffer ? this.buffer.length : 0, now: this.context.currentTime });
    return st.call(this, when, off, dur);
  };
})();
"""
RESTART_REC = "() => new Promise((res) => { const r = window.__rec; if (!r) return res(); r.onstop = () => { const n = new MediaRecorder(r.stream); window.__chunks = []; n.ondataavailable = (e) => window.__chunks.push(e.data); window.__rec = n; n.start(); res(); }; r.stop(); })"
GRAB_REC = """() => new Promise((res) => { window.__rec.onstop = async () => { const bl = new Blob(window.__chunks); const buf = new Uint8Array(await bl.arrayBuffer()); let s = ''; for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000)); res(btoa(s)); }; window.__rec.stop(); })"""

def secs(t):
    m, rest = t.split(':'); return int(m) * 60 + float(rest.replace(',', '.'))
def semis_track(pg, tag):
    data = pg.evaluate(GRAB_REC)
    open(f'/tmp/circ_{tag}.webm', 'wb').write(base64.b64decode(data))
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', f'/tmp/circ_{tag}.webm', '-ac', '1', '-ar', '48000', f'/tmp/circ_{tag}.wav'], check=True)
    with wave.open(f'/tmp/circ_{tag}.wav') as wf:
        x = np.frombuffer(wf.readframes(wf.getnframes()), dtype='<i2').astype(float)
    win, hop, est = 4096, 960, []
    for i in range(0, len(x) - win, hop):
        seg = x[i:i + win]
        if np.sqrt(np.mean(seg ** 2)) < 300: est.append(None); continue
        sp = np.abs(np.fft.rfft(seg * np.hanning(win), 8 * win))
        f = np.argmax(sp) * SR / (8 * win)
        est.append(round(12 * math.log2(f / 440)))
    runs = []
    for e in est:
        if runs and runs[-1][0] == e: runs[-1][1] += 1
        else: runs.append([e, 1])
    plateaus = [r[0] for r in runs if r[1] >= 4]
    on = [i for i, e in enumerate(est) if e is not None]
    silent = sum(1 for e in est[on[0]:on[-1]] if e is None) if on else -1
    return plateaus, silent
def sample_names(pg, ms, step=100):
    seen = []
    for _ in range(ms // step):
        pg.wait_for_timeout(step)
        t = pg.inner_text('#circNow')
        if not seen or seen[-1] != t: seen.append(t)
    return seen

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=CHROME, args=['--no-sandbox', '--autoplay-policy=no-user-gesture-required'])
    for (w, h, tag) in [(390, 844, 'phone'), (820, 1180, 'pad')]:
        c = b.new_context(viewport={'width': w, 'height': h}, device_scale_factor=2, color_scheme='dark', accept_downloads=True)
        c.add_init_script(TAP)
        pg = c.new_page(); errs = []
        pg.on('pageerror', lambda e: errs.append('PAGEERR ' + str(e)))
        pg.on('console', lambda m: errs.append('CONSOLE ' + m.text) if m.type == 'error' else None)
        pg.goto(URL); pg.wait_for_timeout(1200)
        with pg.expect_file_chooser() as fc: pg.click('.track:nth-child(1) [data-act=load]')
        fc.value.set_files(SINE); pg.wait_for_timeout(1500)
        bb = pg.query_selector('#wave').bounding_box()
        x1, x2 = (40, 100) if tag == 'phone' else (60, 200)
        pg.mouse.move(bb['x'] + x1, bb['y'] + 60); pg.mouse.down(); pg.mouse.move(bb['x'] + x2, bb['y'] + 60, steps=6); pg.mouse.up(); pg.wait_for_timeout(300)
        A, B = secs(pg.inner_text('#tA')), secs(pg.inner_text('#tB'))
        L = B - A
        print(tag, f'loop {A:.2f}-{B:.2f} ({L:.2f} s)')
        if pg.get_attribute('#fxToggle', 'aria-expanded') != 'true': pg.click('#fxToggle')
        print(tag, 'hints:', pg.inner_text('#circHintR'), '|', pg.inner_text('#circHintL'), '| n options', pg.evaluate("document.getElementById('circN').options.length"), '| first', repr(pg.evaluate("document.getElementById('circN').options[0].text")))
        pg.query_selector('.circ-item').screenshot(path=f'{OUT}/circle_settings_{tag}.png')

        # 1 raz w każdej tonacji, w prawo: nazwy w pasku i dźwięk
        pg.select_option('#circN', '1')
        pg.evaluate(RESTART_REC); pg.evaluate('window.__starts.length = 0')
        pg.click('#circStart'); pg.wait_for_timeout(300)
        print(tag, 'bar visible:', pg.is_visible('#circBar'), '| play label', pg.get_attribute('#play', 'aria-label'), '| semi disabled', pg.evaluate("document.getElementById('semi').disabled"), '| summary', repr(pg.inner_text('#fxSummary')))
        pg.query_selector('#circBar').screenshot(path=f'{OUT}/circle_bar_{tag}.png')
        names = sample_names(pg, int((13 * L + 0.8) * 1000))
        print(tag, 'names (n=1, right):', names)
        print(tag, 'names ok:', names[:13] == NAMES_R + ['C'])
        pg.click('#play'); pg.wait_for_timeout(200)
        plateaus, silent = semis_track(pg, tag + '_right')
        print(tag, 'audio semitones:', plateaus[:14], '| expected', RIGHT + [0], '| ok', plateaus[:13] == RIGHT + [0], '| silent windows', silent)
        st = pg.evaluate('window.__starts')
        st = sorted(st, key=lambda s: s['when'])
        exact = [abs((y['when'] - x['when']) - (x['le'] - x['ls'])) < 1e-4 for x, y in zip(st, st[1:])]
        print(tag, 'key changes exactly at the end of each pass:', sum(exact), '/', len(exact), '| loop sources', all(s['loop'] for s in st), '| start at loopStart', all(abs(s['off'] - s['ls']) < 1e-6 for s in st[1:]))

        # ∞: zostaje w tonacji, Następna zmienia na końcu przejścia, Poprzednia cofa
        def ensure_play():
            if pg.get_attribute('#play', 'aria-label') != 'Pauza': pg.click('#play')
        pg.select_option('#circN', '0')
        pg.click('#toStart'); ensure_play(); pg.wait_for_timeout(int(2.5 * L * 1000) + 300)
        print(tag, '∞ after 2.5 loops:', pg.inner_text('#circNow'), '|', repr(pg.inner_text('#circRep')))
        pg.evaluate('window.__starts.length = 0')
        t_click = pg.evaluate('0')
        pg.click('#circFwd'); pg.wait_for_timeout(60)
        print(tag, 'after Następna tap:', pg.inner_text('#circNow'), '| next box', pg.inner_text('#circNextLbl'), pg.inner_text('#circNext'), '| pending', pg.evaluate("document.getElementById('circNextBox').classList.contains('pending')"))
        pg.wait_for_timeout(int(L * 1000) + 400)
        st = pg.evaluate('window.__starts')
        print(tag, 'after one loop:', pg.inner_text('#circNow'), pg.inner_text('#circShift'), '| count', pg.inner_text('#circCount'), '| new source offset', [round(s['off'], 3) for s in st][:1], '= loopStart', [round(s['ls'], 3) for s in st][:1])
        pg.click('#circFwd'); pg.click('#circFwd'); pg.wait_for_timeout(int(L * 1000) + 400)
        print(tag, 'two taps:', pg.inner_text('#circNow'), '| count', pg.inner_text('#circCount'))
        pg.click('#circPrev'); pg.wait_for_timeout(int(L * 1000) + 400)
        print(tag, 'Poprzednia:', pg.inner_text('#circNow'))
        # pauza i wznowienie: ta sama tonacja
        pg.click('#play'); pg.wait_for_timeout(300)
        k1, now1, lab1 = pg.inner_text('#circNow'), pg.inner_text('#now'), pg.get_attribute('#play', 'aria-label')
        pg.wait_for_timeout(500); now2 = pg.inner_text('#now')
        pg.click('#play'); pg.wait_for_timeout(400)
        print(tag, 'pause:', lab1, '| time held', now1 == now2, '| resume: key', k1, '->', pg.inner_text('#circNow'), '| icon', pg.get_attribute('#play', 'aria-label'))
        # −5 zostaje w pętli i w tej samej tonacji
        pg.click('[data-skip="-5"]'); pg.wait_for_timeout(300)
        t = secs(pg.inner_text('#now'))
        print(tag, '-5: key', pg.inner_text('#circNow'), '| time in loop', A - 0.05 <= t <= B + 0.05)
        # w lewo
        pg.click('[data-cdir="-1"]'); pg.select_option('#circN', '1'); pg.click('#toStart'); ensure_play()
        names = sample_names(pg, int((4 * L + 0.6) * 1000))
        print(tag, 'left names:', names[:5], '| title', pg.inner_text('#circDirTxt'))
        pg.click('#play'); pg.wait_for_timeout(200)
        # tonacja nagrania: nazwy od F; zapamiętana w sesji
        pg.select_option('#circKey', '5')
        print(tag, 'key F: hints', pg.inner_text('#circHintR'), '|', pg.inner_text('#circHintL'), '| now', pg.inner_text('#circNow'))
        pg.click('[data-cdir="1"]')
        # Zakończ
        pg.click('#circEnd'); pg.wait_for_timeout(200)
        print(tag, 'ended: bar hidden', not pg.is_visible('#circBar'), '| button', repr(pg.inner_text('#circStart')), '| semi enabled', not pg.evaluate("document.getElementById('semi').disabled"))
        pg.wait_for_timeout(1200)
        pg.reload(); pg.wait_for_timeout(2500)
        if pg.get_attribute('#fxToggle', 'aria-expanded') != 'true': pg.click('#fxToggle')
        print(tag, 'after reload: key select', pg.evaluate("document.getElementById('circKey').value"), '| n', pg.evaluate("document.getElementById('circN').value"), '| dir right', pg.get_attribute('[data-cdir="1"]', 'aria-pressed'))
        # eksport: 1 raz w każdej tonacji = 12 przejść pętli
        pg.select_option('#circN', '1')
        pg.click('#bounce'); pg.wait_for_timeout(300)
        pg.click('#bounceCircle'); pg.wait_for_timeout(9000)
        with pg.expect_download(timeout=15000) as dl: pg.click('#bounceShare')
        path = dl.value.path()
        dur = float(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path], capture_output=True, text=True).stdout.strip())
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', path, '-ac', '1', '-ar', '48000', f'/tmp/circ_exp_{tag}.wav'], check=True)
        with wave.open(f'/tmp/circ_exp_{tag}.wav') as wf:
            x = np.frombuffer(wf.readframes(wf.getnframes()), dtype='<i2').astype(float)
        seq = []
        for k in range(12):
            mid = int((k + 0.5) * L * SR); seg = x[mid - 2048: mid + 2048]
            sp = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), 8 * len(seg)))
            seq.append(round(12 * math.log2((np.argmax(sp) * SR / (8 * len(seg))) / 440)))
        print(tag, 'export:', dl.value.suggested_filename, '| duration', round(dur, 2), '| expected ≈', round(12 * L, 2), '| keys', seq, '| ok', seq == RIGHT)
        pg.click('#bounceClose')
        print(tag, 'ERRS', errs)
        c.close()
    b.close()
