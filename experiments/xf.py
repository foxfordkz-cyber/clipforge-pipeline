"""Model of FFmpeg's xfade chain: which frame of which scene is shown in every output frame."""
import random
def us(n, fps): return (n * 10**6 * 2 + fps) // (2 * fps)          # av_rescale_q, nearest
def chain(L, O, fps, tb="us"):
    pts = (lambda n: us(n, fps)) if tb == "us" else (lambda n: n)
    sec = lambda frames: round(round(frames / fps, 6) * 10**6)      # num(): 6 decimals; the option is read in microseconds
    conv = (lambda t: t) if tb == "us" else (lambda t: round(t * fps / 10**6))
    a = [(pts(n), (0, n)) for n in range(L[0])]; length = L[0]
    for k, o in enumerate(O):
        b = [(pts(n), (k + 1, n)) for n in range(L[k + 1])]
        start = a[0][0] + conv(sec(length - o)); dur = conv(sec(o)); out = []; j = 0; shift = None; done = False
        for p, what in a:
            if start > p: out.append((p, what)); continue
            if j >= len(b): break
            if shift is None: shift = p - b[0][0]
            out.append((p, ("mix", what, b[j][1]) if p > start or True else what)); j += 1
            if p - start > dur: done = True; break
        for p, what in b[j:]: out.append((p + (shift or 0), what))
        a = out; length += L[k + 1] - o
    return a
def first_shown(a, scenes):
    seen = {}
    for i, (_, w) in enumerate(a):
        w = w[2] if w[0] == "mix" else w
        if isinstance(w[0], int) and w[0] not in seen: seen[w[0]] = i - w[1]
    return [seen.get(k) for k in range(scenes)]
def wanted(L, O):
    s = [0]
    for n, o in zip(L, O): s.append(s[-1] + n - o)
    return s[:len(L)]
if __name__ == "__main__":
    L = [142,124,124,106,142,124,124,107]; starts = [0,127,239,351,442,569,681,793]
    O = [starts[i] + L[i] - starts[i+1] for i in range(7)]
    w = wanted(L, O)
    print("overlaps", O); 
    for tb in ("us", "frames"):
        a = chain(L, O, 30, tb); f = first_shown(a, 8)
        print(tb, "whole video, start of each scene minus wanted:", [x - y for x, y in zip(f, w)], "frames", len(a))
    a = chain(L[4:], O[4:], 30); print("us, scenes 4-7 alone:", [x - y for x, y in zip(first_shown(a, 4), wanted(L[4:], O[4:]))], len(a))
    bad = 0; example = None; frames_wrong = 0
    rng = random.Random(1)
    for _ in range(2000):
        n = rng.randint(3, 16); L = [rng.randint(40, 150) for _ in range(n)]; O = [rng.randint(4, 15) for _ in range(n - 1)]
        a = chain(L, O, 30); d = [x - y for x, y in zip(first_shown(a, n), wanted(L, O))]
        b = chain(L, O, 30, "frames"); assert first_shown(b, n) == wanted(L, O) and len(b) == sum(L) - sum(O)
        bad += any(d); frames_wrong += len(a) != sum(L) - sum(O)
        if any(d) and (example is None or n < len(example[0])): example = (L, O, d)
    print("random videos with a wrong start in microseconds:", bad, "of 2000; wrong number of frames:", frames_wrong, "; smallest:", example)
