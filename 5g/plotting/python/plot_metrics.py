import pandas as pd
import matplotlib.pyplot as plt
import seaborn as sns
import numpy as np
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA = PROJECT_ROOT / 'experiments' / 'historical' / 'tables' / 'metrics_datarss.csv'
OUTPUT_DIR = PROJECT_ROOT / 'experiments' / 'new_runs' / 'plots' / 'python_metrics'


def _save_plot(filename):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    plt.savefig(OUTPUT_DIR / filename)

# 设置中文字体支持
plt.rcParams["font.family"] = ["SimHei", "WenQuanYi Micro Hei", "Heiti TC"]
plt.rcParams['axes.unicode_minus'] = False  # 解决负号显示问题


# 读取CSV文件
def read_metrics_data(file_path=DEFAULT_DATA):
    try:
        df = pd.read_csv(file_path)
        print(f"成功读取数据，共{len(df)}行，{len(df.columns)}列")
        return df
    except FileNotFoundError:
        print(f"文件 {file_path} 不存在，请检查路径是否正确。")
        return None


# 绘制QoS随时间变化趋势图（假设数据按时间顺序排列）
def plot_qos_trend(df):
    plt.figure(figsize=(10, 6))
    plt.plot(df['QOS'], marker='o', linestyle='-', color='blue')
    plt.title('QoS随时间变化趋势')
    plt.xlabel('时间点')
    plt.ylabel('QoS')
    plt.grid(True, linestyle='--', alpha=0.7)
    plt.tight_layout()
    _save_plot('qos_trend.png')
    plt.show()


# 绘制切换率与失败率关系散点图
def plot_handover_vs_failure(df):
    plt.figure(figsize=(10, 6))
    plt.scatter(df['handover_rate'], df['failure'], alpha=0.5, color='green')
    plt.title('切换率与失败率关系')
    plt.xlabel('切换率')
    plt.ylabel('失败率')
    plt.grid(True, linestyle='--', alpha=0.7)
    plt.tight_layout()
    _save_plot('handover_vs_failure.png')
    plt.show()


# 绘制各指标箱线图
def plot_boxplot(df):
    plt.figure(figsize=(12, 8))
    df.boxplot(column=['QOS', 'handover_rate', 'bitrate', 'failure', 'U_B', 'U_C', 'U_D'])
    plt.title('各指标分布箱线图')
    plt.ylabel('值')
    plt.xticks(rotation=45)
    plt.tight_layout()
    _save_plot('metrics_boxplot.png')
    plt.show()


# 绘制相关系数热图
def plot_correlation_heatmap(df):
    plt.figure(figsize=(10, 8))
    corr = df.corr()
    sns.heatmap(corr, annot=True, cmap='coolwarm', fmt='.2f', square=True)
    plt.title('各指标相关系数热图')
    plt.tight_layout()
    _save_plot('correlation_heatmap.png')
    plt.show()


# 绘制U_B、U_C、U_D对比图
def plot_utility_comparison(df):
    plt.figure(figsize=(12, 6))
    x = np.arange(len(df))
    width = 0.25

    plt.bar(x - width, df['U_B'], width, label='U_B')
    plt.bar(x, df['U_C'], width, label='U_C')
    plt.bar(x + width, df['U_D'], width, label='U_D')

    plt.title('U_B、U_C、U_D对比')
    plt.xlabel('样本')
    plt.ylabel('效用值')
    plt.xticks(x, [f'S{i}' for i in range(len(df))], rotation=45)
    plt.legend()
    plt.tight_layout()
    _save_plot('utility_comparison.png')
    plt.show()


# 主函数
def visualize_metrics_data(file_path=DEFAULT_DATA):
    df = read_metrics_data(file_path)
    if df is not None:
        print("数据基本信息：")
        df.info()

        # 绘制各种图表
        plot_qos_trend(df)
        #plot_handover_vs_failure(df)
        #plot_boxplot(df)
        #plot_correlation_heatmap(df)
        #plot_utility_comparison(df)
        #


if __name__ == "__main__":
    visualize_metrics_data()
