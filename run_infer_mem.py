# run_infer_mem.py
import time
from pathlib import Path
from stable_baselines3 import PPO
from hk_env_mem import HKMemEnv

HERE = Path(__file__).parent.resolve()
MODEL_PATH = HERE / "ppo_hk_mem_demo.zip"      # 固定到脚本同目录

if __name__ == "__main__":
    env = HKMemEnv(step_duration=0.08, max_steps=300, hp_scale=1000.0)

    if MODEL_PATH.exists():
        print(f"[INFO] 加载模型: {MODEL_PATH}")
        model = PPO.load(str(MODEL_PATH))
    else:
        # 兜底：没模型就先快速训练一小会儿，保证流程打通
        print("[WARN] 未找到模型，先快速训练 10k 步并保存（仅打通流程）。")
        model = PPO("MlpPolicy", env, verbose=1)
        model.learn(total_timesteps=10_000)
        model.save(str(MODEL_PATH.with_suffix("")))  # SB3 会自动加 .zip
        print(f"[INFO] 已保存模型: {MODEL_PATH}")

    obs, info = env.reset()
    print("开始推理，Ctrl+C 退出")
    try:
        while True:
            action, _ = model.predict(obs, deterministic=True)
            obs, reward, terminated, truncated, info = env.step(int(action))
            if terminated or truncated:
                print("回合结束：", info)
                obs, info = env.reset()
            time.sleep(0.01)
    except KeyboardInterrupt:
        pass
    finally:
        env.close()
