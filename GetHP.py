# -*- coding: utf-8 -*-
"""
GetHP.py — Hollow Knight 内存读取（UnityPlayer.dll + 多级偏移）

修复点 v3：
- Player/Hornet 都增加自动“轴向/符号判定”（自动在 (x,y)、(y,x)、± 的组合中选最合理）
- 保留：Hornet 的 “x≈0 多帧” 判定 以及 “来源切换后跳过一次速度约束”
- 更积极的 root 深扫顺序，尽量避开常见的 scale/单位向量/常量对
"""

import ctypes
from ctypes import wintypes
import struct
import psutil
import win32api
import win32con
import win32gui
import win32process
import math
import os
import time

# =========================
# 偏移链配置（按你现有版本）
# =========================

SELF_HP_CHAIN = {
    "base": "unity",
    "offsets": [0x019D7CF0, 0x10, 0x80, 0x28, 0x30, 0x238, 0x58, 0x190],
    "dtype": "i",
}

SOUL_CHAIN = {
    "base": "unity",
    "offsets": [0x019D7CF0, 0x10, 0x38, 0xF0, 0x28, 0x68, 0x218, 0x1CC],
    "dtype": "i",
}

BOSS_HP_CHAIN = {
    "base": "unity",
    "offsets": [0x019D4478, 0x238, 0x120, 0x70, 0x68, 0x28, 0x38, 0x140],
    "dtype": "i",
}

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype  = wintypes.HANDLE
kernel32.ReadProcessMemory.argtypes = [
    wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID, ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
kernel32.ReadProcessMemory.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype  = wintypes.BOOL

_DTYPE_SIZE = {"b":1,"B":1,"h":2,"H":2,"i":4,"I":4,"q":8,"Q":8,"f":4,"d":8}


class Hp_getter:
    # 常见 XY 组合
    _XY_COMBOS_DIRECT = [(0x61C, 0x620)]  # 备用直读
    _XY_COMBOS_CHILDREN = [
        (0x38, 0x44, 0x48),  # 你这边玩家多次命中
        (0x20, 0x44, 0x48),
        (0x50, 0x44, 0x48),
        (0x18, 0x0C, 0x10),
        (0x10, 0x0C, 0x10),
        # (0x28, 0x2C, 0x30),  # 常见 localScale，保留给扫瞄但会被过滤器干掉
        (0x30, 0x34, 0x38),
    ]

    # 约束参数
    MAX_DIST_TO_PLAYER = 60.0    # 放宽一点，避免误杀
    MAX_ENTITY_SPEED   = 120.0
    MIN_DT             = 1e-3

    # “零轴连击”阈值：x≈0 连续这么多帧就把当前来源判为不可靠，强制换来源
    ZERO_X_STREAK_LIMIT = 6
    ZERO_EPS = 1e-3

    def __init__(self, auto_refresh_modules: bool = True):
        pid = self._resolve_hk_pid()
        ACCESS = win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ

        self.hproc_py = win32api.OpenProcess(ACCESS, False, int(pid))
        if not self.hproc_py:
            raise RuntimeError(f"[pywin32] OpenProcess 失败：pid={pid}。")

        self.hproc_ctypes = kernel32.OpenProcess(ACCESS, False, int(pid))
        if not self.hproc_ctypes:
            raise RuntimeError(f"[ctypes] OpenProcess 失败：pid={pid}，LastError={ctypes.get_last_error()}。")

        self.ptr_size = ctypes.sizeof(ctypes.c_void_p)

        self.Exe = None
        self.UnityPlayer = None
        self.mono = None

        # 玩家/Hornet 状态
        self._last_player_xy = None
        self._last_player_ts = None
        self._last_player_src = None

        self._last_hornet_xy = None
        self._last_hornet_ts = None
        self._last_hornet_src = None
        self._hornet_zero_x_streak = 0

        if auto_refresh_modules:
            self._refresh_modules()

    def __del__(self):
        try:
            if getattr(self, "hproc_ctypes", None):
                kernel32.CloseHandle(self.hproc_ctypes)
        except Exception:
            pass

    # ---------- 进程/模块 ----------
    def _resolve_hk_pid(self) -> int:
        name_keys = ["hollow_knight.exe", "hollow knight.exe", "hollow_knight", "hollow knight"]
        for p in psutil.process_iter(["pid", "name"]):
            try:
                n = (p.info.get("name") or "").lower()
                if any(k in n for k in name_keys):
                    return int(p.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        target_hwnd = None
        def _enum(hwnd, _):
            nonlocal target_hwnd
            if win32gui.IsWindowVisible(hwnd):
                title = (win32gui.GetWindowText(hwnd) or "").lower()
                cls   = (win32gui.GetClassName(hwnd) or "").lower()
                if "hollow" in title or "knight" in title or "unity" in cls:
                    target_hwnd = hwnd
                    return False
            return True
        win32gui.EnumWindows(_enum, None)
        if target_hwnd:
            _, pid = win32process.GetWindowThreadProcessId(target_hwnd)
            return int(pid)
        raise RuntimeError("找不到 Hollow Knight 进程。")

    def _refresh_modules(self):
        mods = win32process.EnumProcessModules(self.hproc_py)
        exe = unity = mono = None
        for hMod in mods:
            try:
                path = win32process.GetModuleFileNameEx(self.hproc_py, hMod) or ""
            except Exception:
                continue
            low = path.lower()
            base_addr = int(hMod)
            if low.endswith("hollow_knight.exe") or low.endswith("hollow knight.exe"):
                exe = base_addr
            elif low.endswith("unityplayer.dll"):
                unity = base_addr
            elif "mono" in low and low.endswith(".dll"):
                mono = base_addr
        self.Exe = exe or self.Exe
        self.UnityPlayer = unity or self.UnityPlayer
        self.mono = mono or self.mono

    def debug_print_bases(self):
        print("Exe base        :", hex(self.Exe) if self.Exe else None)
        print("UnityPlayer base:", hex(self.UnityPlayer) if self.UnityPlayer else None)
        print("Mono base       :", hex(self.mono) if self.mono else None)

    # ---------- 读内存 ----------
    def _rpm(self, address: int, size: int) -> bytes:
        buf = ctypes.create_string_buffer(size)
        br = ctypes.c_size_t(0)
        ok = kernel32.ReadProcessMemory(
            self.hproc_ctypes, ctypes.c_void_p(address), buf, size, ctypes.byref(br),
        )
        if not ok or br.value == 0:
            return b""
        return buf.raw[: br.value]

    def _read_ptr(self, address: int):
        sz = self.ptr_size
        data = self._rpm(address, sz)
        if not data or len(data) < sz:
            return None
        return struct.unpack("<Q", data)[0] if sz == 8 else struct.unpack("<I", data)[0]

    def _get_base(self, base_name: str) -> int:
        if base_name == "exe":
            if self.Exe is None: self._refresh_modules()
            if self.Exe is None: raise RuntimeError("未找到 hollow_knight.exe 基址。")
            return self.Exe
        elif base_name == "unity":
            if self.UnityPlayer is None: self._refresh_modules()
            if self.UnityPlayer is None: raise RuntimeError("未找到 UnityPlayer.dll 基址。")
            return self.UnityPlayer
        elif base_name == "mono":
            if self.mono is None: self._refresh_modules()
            if self.mono is None: raise RuntimeError("未找到 mono*.dll 基址。")
            return self.mono
        else:
            raise ValueError(f"未知 base：{base_name}")

    def _resolve_pointer_chain(self, base_addr: int, offsets: list) -> int | None:
        if not offsets:
            return None
        p = self._read_ptr(base_addr + offsets[0])
        if p is None:
            return None
        for off in offsets[1:-1]:
            p = self._read_ptr(p + off)
            if p is None:
                return None
        return p + offsets[-1]

    def read_by_chain(self, base_name: str, offsets: list, dtype: str = "i"):
        base = self._get_base(base_name)
        final_addr = self._resolve_pointer_chain(base, offsets)
        if final_addr is None:
            self._refresh_modules()
            base = self._get_base(base_name)
            final_addr = self._resolve_pointer_chain(base, offsets)
            if final_addr is None:
                return None
        size = _DTYPE_SIZE.get(dtype)
        if not size:
            raise ValueError(f"不支持的 dtype: {dtype}")
        data = self._rpm(final_addr, size)
        if not data or len(data) < size:
            return None
        return struct.unpack("<" + dtype, data)[0]

    def _read_f32(self, addr: int):
        b = self._rpm(addr, 4)
        if not b or len(b) < 4:
            return None
        return struct.unpack("<f", b)[0]

    def _chain_steps(self, base_name: str, offsets: list):
        steps = []
        base = self._get_base(base_name)
        if not offsets or len(offsets) < 2:
            return steps
        p = self._read_ptr(base + offsets[0])
        if p is None:
            return steps
        steps.append(p)
        for off in offsets[1:-1]:
            q = self._read_ptr(p + off)
            if q is None:
                return steps
            p = q
            steps.append(p)
        return steps

    def _looks_like_heap_ptr(self, p: int) -> bool:
        return bool(p) and ((p >> 40) < 0x70)

    # ---------- 可置信判定 ----------
    def _is_plausible_xy(self, x, y):
        dbg = os.environ.get("HK_DEBUG_XY") is not None
        if x is None or y is None:
            return False
        if not (math.isfinite(x) and math.isfinite(y)):
            return False
        if abs(x) < 1e-4 and abs(y) < 1e-4:
            return False
        if abs(x) > 1e4 or abs(y) > 1e4:
            return False
        # 单位向量类
        if (abs(x) < 1e-3 and abs(abs(y) - 1.0) < 1e-3) or (abs(y) < 1e-3 and abs(abs(x) - 1.0) < 1e-3):
            if dbg: print(f"[XY] drop unit-like vector ({x:.6f},{y:.6f})")
            return False
        # x≈0 且 y≈整数≥1（常量字段）
        if abs(x) < 1e-3 and (abs(y - round(y)) < 1e-3) and (abs(y) >= 1.0):
            if dbg: print(f"[XY] drop const-like pair ({x:.6f},{y:.6f})")
            return False
        # 常见 localScale（1 或 1.25 一类）
        if (0.9 <= abs(x) <= 1.6) and (0.9 <= abs(y) <= 1.6) and (
            abs(x-1.25) < 0.02 or abs(x-1.0) < 0.02 or abs(y-1.0) < 0.02
        ):
            if dbg: print(f"[XY] drop likely localScale ({x:.4f},{y:.4f})")
            return False
        return True

    def _scan_xy_block(self, base: int, span: int = 0x80):
        for off in range(0, span, 4):
            x = self._read_f32(base + off)
            y = self._read_f32(base + off + 4)
            if self._is_plausible_xy(x, y):
                return x, y, off
        return None, None, None

    def _pick_xy_from_root(self, root_addr: int, prefer_direct=True, debug_tag=""):
        """返回 (x, y, src_signature)
        src_signature 用来标识“来源”，用于切换来源时跳过一次速度约束
        """
        dbg = os.environ.get("HK_DEBUG_XY") is not None

        # 1) 直读
        if prefer_direct:
            for offx, offy in self._XY_COMBOS_DIRECT:
                x = self._read_f32(root_addr + offx)
                y = self._read_f32(root_addr + offy)
                if self._is_plausible_xy(x, y):
                    if dbg:
                        print(f"[XY] {debug_tag} hit DIRECT p+{offx:#x}/{offy:#x} => ({x:.4f},{y:.4f})")
                    return x, y, ("direct", root_addr, offx, offy)

        # 2) 一层子指针
        for fanout, dx, dy in self._XY_COMBOS_CHILDREN:
            child = self._read_ptr(root_addr + fanout)
            if not child or not self._looks_like_heap_ptr(child):
                continue
            x = self._read_f32(child + dx)
            y = self._read_f32(child + dy)
            if self._is_plausible_xy(x, y):
                if dbg:
                    print(f"[XY] {debug_tag} hit *(p+{fanout:#x})+{dx:#x}/{dy:#x} => ({x:.4f},{y:.4f})  child=0x{child:x}")
                return x, y, ("child1", root_addr, fanout, child, dx, dy)

        # 3) 两层深入 + 小扫（更积极）
        FANOUTS = [0x38, 0x28, 0x20, 0x10, 0x18, 0x30, 0x40, 0x48, 0x50]
        for f1 in FANOUTS:
            c1 = self._read_ptr(root_addr + f1)
            if not c1 or not self._looks_like_heap_ptr(c1):
                continue
            for f2 in (0x20, 0x38, 0x18):
                c2 = self._read_ptr(c1 + f2)
                if not c2 or not self._looks_like_heap_ptr(c2):
                    continue
                x, y, off = self._scan_xy_block(c2, span=0x80)
                if x is not None:
                    if dbg:
                        print(f"[XY] {debug_tag} sweep ** *(p+{f1:#x})->*(+{f2:#x}) +{off:#x}/+{off+4:#x} => ({x:.4f},{y:.4f})  gc=0x{c2:x}")
                    return x, y, ("sweep2", root_addr, f1, c1, f2, c2, off, off+4)

        return None, None, None

    # ---------- 方向/符号自动判定 ----------
    def _orient_candidates(self, x, y):
        # (交换 + 符号翻转) 的 8 种组合
        return [
            ("xy",   x,   y),
            ("yx",   y,   x),
            ("-xy", -x,   y),
            ("x-y",  x,  -y),
            ("-yx", -y,   x),
            ("y-x",  y,  -x),
            ("-x-y",-x,  -y),
            ("-y-x",-y,  -x),
        ]

    def _score_orientation(self, ox, oy, last_xy, dt, player_xy=None):
        """打分越低越好：速度突变、与玩家距离异常、x≈0 都会加罚"""
        penalty = 0.0

        # 基础可置信
        if not self._is_plausible_xy(ox, oy):
            return 1e9

        # x≈0 惩罚（但不封死，允许偶发 0）
        if abs(ox) < self.ZERO_EPS and abs(oy) > 0.5:
            penalty += 2.0

        # 与玩家距离
        if player_xy is not None:
            px, py = player_xy
            dist = math.hypot(ox - px, oy - py)
            if dist > self.MAX_DIST_TO_PLAYER:
                penalty += 5.0 + 0.1 * (dist - self.MAX_DIST_TO_PLAYER)

        # 速度/跳变
        if last_xy is not None and dt is not None and dt > 0:
            lx, ly = last_xy
            jump = math.hypot(ox - lx, oy - ly)
            vmax = self.MAX_ENTITY_SPEED * dt + 2.0
            if jump > vmax:
                penalty += 3.0 + (jump - vmax) / max(vmax, 1e-3)

        return penalty

    def _pick_best_oriented_xy(self, x, y, last_xy, dt, player_xy=None, who="entity"):
        dbg = os.environ.get("HK_DEBUG_XY") is not None
        best = None
        best_tag = None
        best_score = 1e18
        for tag, ox, oy in self._orient_candidates(x, y):
            s = self._score_orientation(ox, oy, last_xy, dt, player_xy)
            if s < best_score:
                best_score, best, best_tag = s, (ox, oy), tag

        if dbg and best is not None:
            print(f"[XY] {who} orientation pick {best_tag} with score={best_score:.3f} -> ({best[0]:.4f},{best[1]:.4f})")

        return best, best_tag, best_score

    # ---------- 对外接口 ----------
    def get_self_hp(self) -> int | None:
        val = self.read_by_chain(SELF_HP_CHAIN["base"], SELF_HP_CHAIN["offsets"], SELF_HP_CHAIN["dtype"])
        return int(val) if val is not None else None

    def get_soul(self) -> int | None:
        val = self.read_by_chain(SOUL_CHAIN["base"], SOUL_CHAIN["offsets"], SOUL_CHAIN["dtype"])
        return int(val) if val is not None else None

    def get_boss_hp(self) -> int | None:
        val = self.read_by_chain(BOSS_HP_CHAIN["base"], BOSS_HP_CHAIN["offsets"], BOSS_HP_CHAIN["dtype"])
        if val is None:
            return None
        v = int(val)
        if v < 0:   return -1
        if v > 900: return 901
        return v

    def get_player_xy(self):
        steps = self._chain_steps(SELF_HP_CHAIN["base"], SELF_HP_CHAIN["offsets"])
        if not steps:
            self._last_player_ts = time.time()
            return 0.0, 0.0

        # root 顺序：更深的更可能是真位置
        roots = [steps[-1]]
        if len(steps) >= 2: roots.append(steps[-2])
        if len(steps) >= 3: roots.append(steps[-3])

        dbg = os.environ.get("HK_DEBUG_XY") is not None
        now = time.time()
        dt = None
        if self._last_player_ts is not None:
            dt = max(now - self._last_player_ts, self.MIN_DT)

        px = py = None
        src_sig = None

        for i, r in enumerate(roots):
            # 对 player 也开启自动方向判定
            x, y, src = self._pick_xy_from_root(r, prefer_direct=False, debug_tag=f"player root[{i}] 0x{r:x}")
            if x is None:
                continue
            # 选 orientation（不基于玩家距离）
            best, tag, score = self._pick_best_oriented_xy(x, y, self._last_player_xy, dt, player_xy=None, who="player")
            if best is None or score >= 1e8:
                continue
            px, py = best
            src_sig = src
            break

        if px is None or py is None:
            # 没拿到新的，回退上一帧
            if self._last_player_xy is not None:
                return self._last_player_xy
            self._last_player_ts = now
            return 0.0, 0.0

        self._last_player_xy = (float(px), float(py))
        self._last_player_ts = now
        self._last_player_src = src_sig
        return float(px), float(py)

    def _accept_hornet_candidate(self, cand_xy, src_signature):
        """基于玩家距离 + 速度约束 + 来源切换重基线 + 零轴连击 进行判定"""
        dbg = os.environ.get("HK_DEBUG_XY") is not None
        if cand_xy is None or cand_xy[0] is None:
            return False

        hx, hy = cand_xy
        if not self._is_plausible_xy(hx, hy):
            return False

        # x≈0 连击：超阈值直接否决，迫使换来源
        if abs(hx) < self.ZERO_EPS and (abs(hy) > 0.5):
            self._hornet_zero_x_streak += 1
            if dbg:
                print(f"[XY] hornet zero-x streak = {self._hornet_zero_x_streak}")
            if self._hornet_zero_x_streak >= self.ZERO_X_STREAK_LIMIT:
                if dbg:
                    print("[XY] drop hornet mapping due to persistent x≈0; seeking alternative source")
                return False
        else:
            self._hornet_zero_x_streak = 0

        # 玩家距离限制
        if self._last_player_xy is not None:
            px, py = self._last_player_xy
            dist = math.hypot(hx - px, hy - py)
            if dist > self.MAX_DIST_TO_PLAYER:
                if dbg:
                    print(f"[XY] drop hornet too far: dist={dist:.2f} > {self.MAX_DIST_TO_PLAYER}")
                return False

        # 速度限制（来源改变 -> 跳过一次）
        now = time.time()
        source_changed = (self._last_hornet_src is not None) and (src_signature != self._last_hornet_src)

        if self._last_hornet_xy is not None and self._last_hornet_ts is not None and not source_changed:
            dt = max(now - self._last_hornet_ts, self.MIN_DT)
            lastx, lasty = self._last_hornet_xy
            jump = math.hypot(hx - lastx, hy - lasty)
            vmax = self.MAX_ENTITY_SPEED * dt + 2.0
            if jump > vmax:
                if dbg:
                    print(f"[XY] drop hornet speed jump: jump={jump:.2f} > vmax={vmax:.2f} (dt={dt:.3f})")
                return False

        return True

    def get_hornet_xy(self):
        # 先拿玩家
        if self._last_player_xy is None:
            try:
                self.get_player_xy()
            except Exception:
                pass

        steps = self._chain_steps(BOSS_HP_CHAIN["base"], BOSS_HP_CHAIN["offsets"])
        if not steps:
            return self._last_hornet_xy if self._last_hornet_xy else (None, None)

        # root 顺序：更深优先
        roots = [steps[-1]]
        if len(steps) >= 2: roots.append(steps[-2])
        if len(steps) >= 3: roots.append(steps[-3])

        dbg = os.environ.get("HK_DEBUG_XY") is not None
        now = time.time()
        dt = None
        if self._last_hornet_ts is not None:
            dt = max(now - self._last_hornet_ts, self.MIN_DT)

        candidate = None
        cand_src  = None

        for i, r in enumerate(roots):
            # Hornet 默认不优先直读，避免老命中那条 x=0 的字段
            x, y, src = self._pick_xy_from_root(r, prefer_direct=False, debug_tag=f"hornet root[{i}] 0x{r:x}")
            if x is None or y is None:
                continue

            # 自动选择最合理的轴向/符号
            best, tag, score = self._pick_best_oriented_xy(
                x, y,
                last_xy=self._last_hornet_xy,
                dt=dt,
                player_xy=self._last_player_xy,
                who="hornet",
            )
            if best is None or score >= 1e8:
                continue

            ox, oy = best

            # 再走一次通用接受逻辑（包含 x≈0 连击和速度/距离/来源切换）
            if self._accept_hornet_candidate((ox, oy), src_signature=src):
                candidate = (float(ox), float(oy))
                cand_src  = src
                break
            else:
                continue

        if candidate is not None:
            self._last_hornet_xy = candidate
            self._last_hornet_ts = now
            self._last_hornet_src = cand_src
            return candidate

        if self._last_hornet_xy is not None:
            return self._last_hornet_xy

        return (None, None)


if __name__ == "__main__":
    r = Hp_getter()
    r.debug_print_bases()
    print("Self HP:", r.get_self_hp())
    print("SOUL   :", r.get_soul())
    print("BossHP :", r.get_boss_hp())
    print("Player :", r.get_player_xy())
    print("Hornet :", r.get_hornet_xy())
