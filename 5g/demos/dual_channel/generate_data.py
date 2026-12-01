import numpy as np
import random
from datetime import datetime
from pathlib import Path

DEFAULT_OUTPUT = Path(__file__).resolve().parent / 'generated' / 'network_data.csv'


class DataGenerator:
    def __init__(self, output_file=DEFAULT_OUTPUT, pattern="random", samples=1000):
        """
        数据生成器
        output_file: 输出文件名
        pattern: 数据模式，random(随机) 或 trend(趋势)
        samples: 生成样本数
        """
        self.output_file = Path(output_file)
        self.pattern = pattern
        self.samples = samples
        self.header = "snr_5g,ping_5g,score_5g,real_5g,snr_zizu,ping_zizu,score_zizu,real_zizu,timestamp\n"

    def generate_random_data(self):
        """生成随机网络数据"""
        # 5G数据
        snr_5g = 15 + np.random.normal(0, 3)
        ping_5g = 30 + np.random.exponential(10)
        base_5g_score = max(0, min(100, 50 + np.random.normal(0, 5)))
        real_5g = max(0, min(100, 0.6 * base_5g_score + 0.2 * snr_5g - 0.2 * ping_5g))

        # 自组网数据
        snr_zizu = 10 + np.random.normal(0, 4)
        ping_zizu = 50 + np.random.exponential(15)
        base_zizu_score = max(0, min(100, 50 + np.random.normal(0, 5)))
        real_zizu = max(0, min(100, 0.6 * base_zizu_score + 0.2 * snr_zizu - 0.2 * ping_zizu))

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return (snr_5g, ping_5g, base_5g_score, real_5g, snr_zizu, ping_zizu, base_zizu_score, real_zizu, timestamp)

    def generate_trend_data(self):
        """生成带趋势的网络数据"""
        t = self.samples  # 当前样本数
        # 5G趋势 (正弦波动)
        trend_5g = 50 + 10 * np.sin(t / 10)
        trend_zizu = 50 - 10 * np.sin(t / 10)

        # 5G数据
        snr_5g = 15 + 5 * np.sin(t / 5) + np.random.normal(0, 2)
        ping_5g = 30 + 10 * np.cos(t / 5) + np.random.exponential(5)
        base_5g_score = max(0, min(100, trend_5g + np.random.normal(0, 3)))
        real_5g =20+ max(0, min(100, 0.6 * base_5g_score + 0.2 * snr_5g - 0.2 * ping_5g))

        # 自组网数据
        snr_zizu = 15+ 5 * np.sin(t / 5) + np.random.normal(0, 2)
        ping_zizu = 50 - 10 * np.cos(t / 5) + np.random.exponential(5)
        base_zizu_score = max(0, min(100, trend_zizu + np.random.normal(0, 3)))
        real_zizu =20+ max(0, min(100, 0.6 * base_zizu_score + 0.2 * snr_zizu - 0.2 * ping_zizu))

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.samples += 1
        return (snr_5g, ping_5g, base_5g_score, real_5g, snr_zizu, ping_zizu, base_zizu_score, real_zizu, timestamp)

    def generate_and_save(self):
        """生成数据并保存到文件"""
        self.output_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.output_file, 'w') as f:
            f.write(self.header)
            for _ in range(self.samples):
                if self.pattern == "random":
                    data = self.generate_random_data()
                else:
                    data = self.generate_trend_data()
                f.write(",".join(map(str, data)) + "\n")
        print(f"已生成{self.samples}条数据并保存到{self.output_file}")


if __name__ == "__main__":
    # 生成1000条趋势模式的数据
    generator = DataGenerator(pattern="trend", samples=1000)
    generator.generate_and_save()
