from GetHP import Hp_getter
import time
import os

# 开启调试打印（观察“orientation pick …”即可知道是否发生了轴/符号自动修正）
os.environ["HK_DEBUG_XY"] = "1"

r = Hp_getter()
print("Bases:")
r.debug_print_bases()

print("\n实时测试（Ctrl+C 退出）")
try:
    while True:
        px, py = r.get_player_xy()
        hx, hy = r.get_hornet_xy()

        def fmt(v):
            return "None" if v is None else f"{v:.2f}"

        print(f"PlayerXY=({fmt(px)},{fmt(py)})   HornetXY=({fmt(hx)},{fmt(hy)})")
        time.sleep(0.10)
except KeyboardInterrupt:
    pass
