import time
import numpy as np
import gymnasium as gym
from gymnasium import spaces

# 你自己的模块：
from GetHP import Hp_getter              # 读内存拿 HP（你已有）
from SendKey import PressKey, ReleaseKey # 发送按键（你已有）

# VK codes（SendKey 支持直接传 VK 码）
VK_LEFT  = 0x25
VK_UP    = 0x26
VK_RIGHT = 0x27
VK_DOWN  = 0x28
VK_SPACE = 0x20
VK_Z     = 0x5A  # 攻击
VK_X     = 0x58  # 冲刺

class HKMemEnv(gym.Env):
    """
    观测：玩家HP、BossHP（可扩展：玩家/敌人坐标、HP/蓝量变化、上一动作等）
    动作：0 idle, 1 left, 2 right, 3 jump, 4 attack, 5 dash
    奖励：Boss 掉血正奖励、玩家掉血负奖励、存活微奖励
    终止：任一 HP<=0 或 达到最大步数
    """
    metadata = {"render_modes": []}

    def __init__(self,
                 step_duration=0.08,
                 max_steps=300,
                 hp_scale=1000.0,
                 reward_hit=1.0,
                 reward_hurt=1.0,
                 surv_bonus=0.01):
        super().__init__()
        self.step_duration = step_duration
        self.max_steps = max_steps
        self.hp_scale = hp_scale
        self.reward_hit = reward_hit
        self.reward_hurt = reward_hurt
        self.surv_bonus = surv_bonus

        # 观测空间：这里先用 2 维（玩家HP, BossHP），归一化到 0~1 附近
        self.observation_space = spaces.Box(
            low=0.0, high=10.0, shape=(2,), dtype=np.float32
        )
        # 动作空间：6 个离散动作
        self.action_space = spaces.Discrete(6)

        self.reader = Hp_getter()   # 内存读取器（你已有类）
        self.prev_self_hp = None
        self.prev_boss_hp = None
        self.step_count = 0

    # --- Gym API ---
    def reset(self, seed=None, options=None):
        super().reset(seed=seed)
        self._release_all()
        time.sleep(0.1)
        # 读一次初始 HP
        self.prev_self_hp = max(0, int(self.reader.get_self_hp() or 0))
        self.prev_boss_hp = max(0, int(self.reader.get_boss_hp() or 0))
        self.step_count = 0
        obs = self._make_obs(self.prev_self_hp, self.prev_boss_hp)
        info = {}
        return obs, info

    def step(self, action: int):
        self.step_count += 1

        # 执行动作
        self._do_action(action)

        # 等待动作生效
        t0 = time.time()
        while time.time() - t0 < self.step_duration:
            pass

        # 读取新状态
        self_hp = max(0, int(self.reader.get_self_hp() or 0))
        boss_hp = max(0, int(self.reader.get_boss_hp() or 0))

        # 奖励：Boss 掉血 +，玩家掉血 -
        d_boss = max(0, (self.prev_boss_hp - boss_hp))
        d_self = max(0, (self.prev_self_hp - self_hp))
        reward = (self.reward_hit * d_boss) - (self.reward_hurt * d_self) + self.surv_bonus

        # 更新历史
        self.prev_self_hp, self.prev_boss_hp = self_hp, boss_hp

        # 终止条件
        terminated = (self_hp <= 0) or (boss_hp <= 0)
        truncated = (self.step_count >= self.max_steps)

        obs = self._make_obs(self_hp, boss_hp)
        info = {"self_hp": self_hp, "boss_hp": boss_hp, "d_boss": d_boss, "d_self": d_self}
        return obs, float(reward), terminated, truncated, info

    def close(self):
        self._release_all()

    # --- helpers ---
    def _make_obs(self, self_hp, boss_hp):
        # 粗归一化，数值别太极端；后续可加坐标等更多特征
        return np.array([self_hp / self.hp_scale, boss_hp / self.hp_scale], dtype=np.float32)

    def _do_action(self, a: int):
        self._release_all()  # 简单做法：本步按键前先清键（避免卡键）
        if a == 0:
            return
        elif a == 1:
            PressKey(VK_LEFT)
        elif a == 2:
            PressKey(VK_RIGHT)
        elif a == 3:
            PressKey(VK_SPACE)   # 跳
        elif a == 4:
            PressKey(VK_Z)       # 攻击
        elif a == 5:
            PressKey(VK_X)       # 冲刺

    def _release_all(self):
        # 释放可能按住的键，防止“粘键”
        for k in (VK_LEFT, VK_RIGHT, VK_SPACE, VK_Z, VK_X):
            ReleaseKey(k)
