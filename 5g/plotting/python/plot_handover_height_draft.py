import matplotlib.pyplot as plt
import numpy as np

# 模拟数据（实际需替换为你的数据）
height = np.arange(50, 140, 10)
handover_rss = [0.07, 0.06, 0.06, 0.065, 0.065, 0.065, 0.065, 0.07]
handover_rss_h = [0.00, 0.00, 0.00, 0.00, 0.00, 0.00, 0.00, 0.00]
handover_q_learning = [0.06, 0.06, 0.06, 0.06, 0.09, 0.08, 0.08, 0.08]
handover_dqn = [0.03, 0.02, 0.01, 0.01, 0.015, 0.025, 0.045]  # 注意数据长度适配

# 创建图形
plt.figure(figsize=(8, 6))  # 调整画布大小，让布局更合理

# 绘制曲线，设置不同线条样式、颜色、标记
plt.plot(height, handover_rss, label='RSS', color='dimgray', linestyle='-', marker='s', markersize=6)
plt.plot(height, handover_rss_h, label='RSS - H', color='crimson', linestyle='--', marker='o', markersize=6)
plt.plot(height, handover_q_learning, label='Q - learning', color='forestgreen', linestyle='-.', marker='^', markersize=6)
plt.plot(height, handover_dqn, label='DQN', color='navy', linestyle=':', marker='D', markersize=6)

# 坐标轴设置
plt.xlabel('Height(m)', fontsize=12, fontweight='bold')  # 加粗标题，增大字体
plt.ylabel('Handover rate', fontsize=12, fontweight='bold')
plt.xticks(fontsize=10)  # 调整刻度字体大小
plt.yticks(fontsize=10)

# 网格线设置
plt.grid(color='lightgray', linestyle=':', linewidth=0.5)  # 变淡、改样式

# 图例设置
plt.legend(loc='lower right', fontsize=10, frameon=True, facecolor='white', edgecolor='gray')
# 移到右下角，加边框和背景

# 图题设置
plt.title('Comparison of Handover Rates of Different Algorithms at Various Heights', fontsize=14, fontweight='bold', y=1.02)
# 加图题，调整位置

plt.tight_layout()  # 自动优化布局，避免元素重叠
plt.show()