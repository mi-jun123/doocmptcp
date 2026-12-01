import tkinter as tk
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation
import pandas as pd
import os
import argparse
from pathlib import Path

DEFAULT_DATA = Path(__file__).resolve().with_name('network_data.csv')

# 设置中文字体支持
plt.rcParams["font.family"] = ["SimHei", "WenQuanYi Micro Hei", "Heiti TC"]
plt.rcParams['axes.unicode_minus'] = False


class DataPlotter:
    def __init__(self, data_file=DEFAULT_DATA):
        """
        数据绘图器
        data_file: 数据文件路径
        """
        self.data_file = data_file
        self.data = None
        self.load_data()

    def load_data(self):
        """从文件加载数据"""
        if not os.path.exists(self.data_file):
            print(f"数据文件{self.data_file}不存在")
            return None

        try:
            self.data = pd.read_csv(self.data_file)
            print(f"已加载{len(self.data)}条数据")
            return self.data
        except Exception as e:
            print(f"加载数据失败: {e}")
            return None

    def get_data_at_frame(self, frame):
        """获取指定帧的数据"""
        if self.data is None or frame >= len(self.data):
            return None

        row = self.data.iloc[frame]
        return (row['snr_5g'], row['ping_5g'], row['score_5g'], row['real_5g'],
                row['snr_zizu'], row['ping_zizu'], row['score_zizu'], row['real_zizu'])


# 主程序
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="双通道模拟评分数据演示")
    parser.add_argument('--data', type=Path, default=DEFAULT_DATA, help="演示 CSV 文件路径")
    args = parser.parse_args()
    # 初始化数据绘图器
    plotter = DataPlotter(data_file=args.data)

    frame = tk.Tk()
    frame.title("双通道网络评分与切换控制")

    fig, ax = plt.subplots(figsize=(10, 5))
    canvas = FigureCanvasTkAgg(fig, master=frame)
    canvas.get_tk_widget().pack(side=tk.LEFT)

    info_label = tk.Label(frame, text="等待数据...", font=("Arial", 12), justify="left", anchor="nw")
    info_label.pack(side=tk.RIGHT, padx=10, pady=10, fill=tk.BOTH)

    x_vals = []
    score_5g_list, score_zizu_list = [], []
    real_score_5g_list, real_score_zizu_list = [], []
    active_score_list = []
    correct_predict_list = []
    current_network = "未知"


    def update(frame_idx):
        global current_network

        # 获取数据
        data = plotter.get_data_at_frame(frame_idx)
        if data is None:
            info_label.config(text="已到达数据末尾")
            return

        snr_5g, ping_5g, score_5g, real_5g, snr_zizu, ping_zizu, score_zizu, real_zizu = data

        if None in (score_5g, score_zizu, real_5g, real_zizu):
            return

        # 切换逻辑
        if score_5g > score_zizu:
            current_network = "5G"
            active_score = score_5g
        else:
            current_network = "自组"
            active_score = score_zizu

        if real_5g > real_zizu:
            true_choice = "5G"
        else:
            true_choice = "自组"

        is_correct = (current_network == true_choice)
        correct_predict_list.append(is_correct)

        x_vals.append(frame_idx)
        score_5g_list.append(score_5g)
        score_zizu_list.append(score_zizu)
        active_score_list.append(active_score)
        real_score_5g_list.append(real_5g)
        real_score_zizu_list.append(real_zizu)

        # 限制数据长度
        if len(x_vals) > 50:
            x_vals.pop(0)
            score_5g_list.pop(0)
            score_zizu_list.pop(0)
            active_score_list.pop(0)
            real_score_5g_list.pop(0)
            real_score_zizu_list.pop(0)

        # 绘制图表
        ax.clear()
        ax.plot(x_vals, score_5g_list, label="5G预测", color="blue")
        ax.plot(x_vals, score_zizu_list, label="自组网预测", color="orange")
        ax.plot(x_vals, active_score_list, label="当前", color="black", linestyle='--')
        ax.plot(x_vals, real_score_5g_list, label="5G真实评分", color="cyan", linestyle=':')
        ax.plot(x_vals, real_score_zizu_list, label="自组网真实评分", color="red", linestyle=':')


        ax.set_title("双通道网络评分与切换控制")
        ax.set_xlabel("时间步")
        ax.set_ylabel("评分")
        ax.legend()
        ax.grid(True)
        canvas.draw()

        # 更新信息标签
        info_label.config(text=f"""当前网络：{current_network}
5G预测评分：{score_5g:.1f}
5G真实评分：{real_5g:.1f} 

自组网预测评分：{score_zizu:.1f}
自组网真实评分：{real_zizu:.1f} 

当前使用评分：{active_score:.1f}
""")


    ani = FuncAnimation(fig, update, interval=2000)
    frame.mainloop()
