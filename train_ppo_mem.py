# train_ppo_mem.py
from pathlib import Path
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import DummyVecEnv
from hk_env_mem import HKMemEnv

HERE = Path(__file__).parent.resolve()
MODEL_STEM = HERE / "ppo_hk_mem_demo"   # 保存到脚本同目录（会生成 .zip）

def make_env():
    return HKMemEnv(step_duration=0.08, max_steps=300, hp_scale=1000.0)

if __name__ == "__main__":
    env = DummyVecEnv([make_env])

    model = PPO(
        policy="MlpPolicy",
        env=env,
        verbose=1,
        learning_rate=2.5e-4,
        n_steps=1024,
        batch_size=256,
        n_epochs=4,
        gamma=0.995,
        gae_lambda=0.95,
        ent_coef=0.01,
        clip_range=0.2,
        tensorboard_log=str(HERE / "tb_logs"),
    )

    model.learn(total_timesteps=50_000)
    model.save(str(MODEL_STEM))  # -> ppo_hk_mem_demo.zip
    print(f"[INFO] 模型已保存到: {MODEL_STEM.with_suffix('.zip')}")
    env.close()
