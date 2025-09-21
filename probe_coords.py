# probe_coords_sweep.py
import time, struct, math, collections
from GetHP import Hp_getter, SELF_HP_CHAIN, BOSS_HP_CHAIN

# 扫描参数（可按需调大/调小）
NEIGHBOR_SPAN   = 0x800   # 在 p 附近扫描的范围
NEIGHBOR_STEP   = 0x4
FANOUT_LIMIT    = 0x200   # 对 p+off 做指针扇出（0..limit，步长8）
FANOUT_STEP     = 0x8
TEST_OFFSETS    = [0x00,0x04,0x08,0x0C,0x10,0x40,0x44,0x48,0xAC,0xB0,0xC0]

SAMPLE_HZ       = 20      # 采样频率
PHASE1_SEC      = 3.0     # 第一段：请只做左右移动
PHASE2_SEC      = 3.0     # 第二段：请做上下（跳/落）

def rpm_f32(r: Hp_getter, addr: int):
    b = r._rpm(addr, 4)
    if not b or len(b)<4: return None
    return struct.unpack("<f", b)[0]

def penultimate_ptr_and_all_steps(r: Hp_getter, base_name: str, offsets: list[int]):
    base = r._get_base(base_name)
    if not offsets or len(offsets) < 2:
        return None, []
    steps = []  # 记录每一步的指针（便于回溯尝试更浅层）
    p = r._read_ptr(base + offsets[0])
    if p is None: return None, steps
    steps.append(p)
    for off in offsets[1:-1]:
        q = r._read_ptr(p + off)
        if q is None: return None, steps
        p = q
        steps.append(p)
    return p, steps  # p 为倒数第二级，steps[-1] == p

def collect_series(r: Hp_getter, roots: dict, duration: float, hz: int):
    """采样一段时间，返回 {key: [(addr, desc) -> [v1,v2,...]]}"""
    period = 1.0 / hz
    samples = int(duration * hz)
    series = {k: collections.defaultdict(list) for k in roots.keys()}

    for _ in range(samples):
        for key, p in roots.items():
            if not p: continue
            # 1) 邻域扫
            for off in range(0, NEIGHBOR_SPAN, NEIGHBOR_STEP):
                addr = p + off
                v = rpm_f32(r, addr)
                if v is not None and math.isfinite(v):
                    series[key][(addr, f"p+0x{off:03X}")].append(v)
            # 2) 指针扇出 + 常见坐标偏移
            for off in range(0, FANOUT_LIMIT, FANOUT_STEP):
                child = r._read_ptr(p + off)
                if child:
                    for t in TEST_OFFSETS:
                        addr = child + t
                        v = rpm_f32(r, addr)
                        if v is not None and math.isfinite(v):
                            series[key][(addr, f"*(p+0x{off:03X})+0x{t:02X}")].append(v)
        time.sleep(period)
    return series

def rank_candidates(series_phase1, series_phase2, topk=8):
    """
    phase1：左右移动 ⇒ X 变化大，Y 相对小
    phase2：上下跳落 ⇒ Y 变化大，X 相对小
    我们按两个阶段的方差差异来打分：
      scoreX = var1 - var2（phase1 明显大）
      scoreY = var2 - var1（phase2 明显大）
    """
    def var(vals):
        if not vals or len(vals)<5: return 0.0
        m = sum(vals)/len(vals)
        return sum((x-m)*(x-m) for x in vals)/len(vals)

    def merge_stats(ser):
        stat = {}
        for key, data in ser.items():
            # key: "player"/"hornet"
            stat[key] = []
            for (addr, desc), vs in data.items():
                stat[key].append(((addr, desc), var(vs)))
        return stat

    s1 = merge_stats(series_phase1)
    s2 = merge_stats(series_phase2)

    # 转为 addr->(desc, var1, var2)
    results = {k:{} for k in s1.keys()}
    for key in results.keys():
        m1 = {addr: (desc, v1) for (addr, desc), v1 in s1.get(key, [])}
        m2 = {addr: (desc, v2) for (addr, desc), v2 in s2.get(key, [])}
        addrs = set(m1.keys()) | set(m2.keys())
        for a in addrs:
            d1, v1 = m1.get(a, ("",0.0))
            d2, v2 = m2.get(a, ("",0.0))
            desc = d1 or d2
            results[key][a] = (desc, v1, v2)

    # 计算得分并排序
    top = {}
    for key, m in results.items():
        scoredX = []
        scoredY = []
        for addr, (desc, v1, v2) in m.items():
            scoredX.append((v1 - v2, addr, desc, v1, v2))
            scoredY.append((v2 - v1, addr, desc, v1, v2))
        scoredX.sort(reverse=True)
        scoredY.sort(reverse=True)
        top[key] = {
            "X_like": scoredX[:topk],
            "Y_like": scoredY[:topk],
        }
    return top

def pretty_print_top(top):
    for key, buckets in top.items():
        print(f"\n=== {key} candidates ===")
        print("---- X-like (phase1 variance >> phase2) ----")
        for score, addr, desc, v1, v2 in buckets["X_like"]:
            print(f"{desc:24s} @ {hex(addr)}  score={score:.4f}  var1={v1:.4f}  var2={v2:.4f}")
        print("---- Y-like (phase2 variance >> phase1) ----")
        for score, addr, desc, v1, v2 in buckets["Y_like"]:
            print(f"{desc:24s} @ {hex(addr)}  score={score:.4f}  var1={v1:.4f}  var2={v2:.4f}")

def main():
    r = Hp_getter()

    # 取“倒数第二级指针 p”，并且也把更浅一两层也纳入尝试（有时坐标挂在更浅层）
    def collect_roots(base, offs):
        p, steps = penultimate_ptr_and_all_steps(r, base, offs)
        roots = []
        if p: roots.append(("player" if base=="unity" else base, p))
        # 把 steps 里更浅的两级也加入（例如 steps[-2], steps[-3]）
        for extra in steps[-3:-1]:
            if extra: roots.append(("player_shallow", extra))
        return roots

    player_roots = collect_roots(SELF_HP_CHAIN["base"], SELF_HP_CHAIN["offsets"])
    hornet_roots = collect_roots(BOSS_HP_CHAIN["base"], BOSS_HP_CHAIN["offsets"])

    roots = {}
    # 去重
    for tag, ptr in player_roots + hornet_roots:
        roots[f"{tag}_{hex(ptr)}"] = ptr

    print("探测根指针：")
    for k,v in roots.items():
        print("  ", k, "=>", hex(v))

    print("\n[阶段1] 仅左右移动 3 秒（不要跳）...")
    s1 = collect_series(r, roots, PHASE1_SEC, SAMPLE_HZ)

    print("[阶段2] 仅上下（跳/落）3 秒（尽量别左右移动）...")
    s2 = collect_series(r, roots, PHASE2_SEC, SAMPLE_HZ)

    top = rank_candidates(s1, s2, topk=10)
    pretty_print_top(top)

if __name__ == "__main__":
    main()
