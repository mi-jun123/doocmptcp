import numpy as np
import matplotlib.pyplot as plt
import matplotlib.animation as animation

# 设置字体为 Times New Roman
plt.rcParams["font.family"] = "Times New Roman"
plt.rcParams["axes.unicode_minus"] = False  # 确保负号正确显示
# 全局字体大小设置
plt.rcParams["font.size"] = 12
plt.rcParams["axes.labelsize"] = 14
plt.rcParams["axes.titlesize"] = 16
plt.rcParams["legend.fontsize"] = 12


class RandomWalker:
    def __init__(self, num_of_points_measured=6561, speed=1.0, time_interval=1.0):
        self.num_of_points_measured = num_of_points_measured
        self.speed = speed
        self.time_interval = time_interval
        self.MS_coordinate = np.zeros((num_of_points_measured, 2))  # 存储移动轨迹坐标

        # 基站坐标设置
        self.num_of_eNBs = 9  # 9个基站
        self.eNB_coordinate = np.zeros([self.num_of_eNBs, 2])
        self.eNB_coordinate[0, :] = [0, 0]
        self.eNB_coordinate[1, :] = [0, 300]
        self.eNB_coordinate[2, :] = [0, -300]
        self.eNB_coordinate[3, :] = [300, 0]
        self.eNB_coordinate[4, :] = [-300, 0]
        self.eNB_coordinate[5, :] = [-300, 300]
        self.eNB_coordinate[6, :] = [300, 300]
        self.eNB_coordinate[7, :] = [300, -300]
        self.eNB_coordinate[8, :] = [-300, -300]

        # 动画控制变量
        self.paused = False
        self.ani = None
        self.fig = None
        self.ax = None

    def new_walk(self, ini_coordinate=np.array([-199.9, 199.9])):
        """生成带边界反射的随机行走路径"""
        current_pos = np.array(ini_coordinate, dtype=np.float64)
        unit = self.speed * self.time_interval  # 每步距离

        # 定义边界范围
        x_min, x_max = -320, 320  # X方向边界
        y_min, y_max = -320, 320  # Y方向边界

        # 初始化移动方向 (1: 右/上, -1: 左/下)
        direction_x = 1
        direction_y = 1

        for t in range(self.num_of_points_measured):
            # 记录当前坐标
            self.MS_coordinate[t] = current_pos.copy()

            # 计算下一个位置
            next_pos = current_pos + np.array([direction_x * unit, direction_y * unit])

            # X边界检查和反射
            if next_pos[0] > x_max:
                next_pos[0] = x_max
                direction_x = -1
            elif next_pos[0] < x_min:
                next_pos[0] = x_min
                direction_x = 1

            # Y边界检查和反射
            if next_pos[1] > y_max:
                next_pos[1] = y_max
                direction_y = -1
            elif next_pos[1] < y_min:
                next_pos[1] = y_min
                direction_y = 1

            # 更新当前位置
            current_pos = next_pos

    def visualize_path(self):
        """可视化移动轨迹和基站位置"""
        # 调整图形大小以获得更好的比例，增加顶部空间容纳图例
        self.fig, self.ax = plt.subplots(figsize=(10, 8))
        self.ax.set_xlim(-350, 350)
        self.ax.set_ylim(-350, 350)
        self.ax.set_xlabel('X Coordinate (m)')
        self.ax.set_ylabel('Y Coordinate (m)')


        self.ax.grid(True, linestyle='--', alpha=0.5)

        # 绘制所有基站
        for i in range(self.num_of_eNBs):
            self.ax.plot(self.eNB_coordinate[i, 0], self.eNB_coordinate[i, 1], 'gs',
                         markersize=14, label='Base Station' if i == 0 else "")

        # 初始坐标
        ini_coordinate = self.MS_coordinate[0]

        # 初始化轨迹和位置标记
        self.line, = self.ax.plot([], [], 'r-', lw=1.5, label='Movement Trajectory')
        self.point, = self.ax.plot([], [], 'ro', markersize=14, label='Current Position')
        self.start_point, = self.ax.plot(ini_coordinate[0], ini_coordinate[1], 'go',
                                         markersize=14, label='Start Point')
        self.end_point, = self.ax.plot([], [], 'yo', markersize=14, label='End Point')

        # 仅保留距离信息，移除Click提示文本
        self.distance_text = self.ax.text(0.02, 0.05, "", transform=self.ax.transAxes,
                                          fontsize=14, bbox=dict(facecolor='w', alpha=0.5))

        def calculate_distance(point1, point2):
            """计算两点之间的欧氏距离"""
            return np.sqrt(np.sum((point1 - point2) ** 2))

        def animate(i):
            """动画更新函数"""
            if not self.paused:
                x = self.MS_coordinate[:i + 1, 0].tolist()
                y = self.MS_coordinate[:i + 1, 1].tolist()
                self.line.set_data(x, y)
                self.point.set_data([x[-1]], [y[-1]])

                # 计算到所有基站的距离
                distances = [calculate_distance(self.MS_coordinate[i], self.eNB_coordinate[j])
                             for j in range(self.num_of_eNBs)]
                nearest_eNB = np.argmin(distances)
                min_distance = distances[nearest_eNB]

                # 更新距离显示
                self.distance_text.set_text(f"Nearest BS: {nearest_eNB}, Distance: {min_distance:.1f}m")

                # 在最后一帧显示终点
                if i == self.num_of_points_measured - 1:
                    self.end_point.set_data([x[-1]], [y[-1]])

            return self.line, self.point, self.start_point, self.end_point, self.distance_text

        def toggle_pause(event):
            """处理点击事件以暂停/继续"""
            self.paused = not self.paused
            if self.paused:
                self.ani.event_source.stop()
            else:
                self.ani.event_source.start()
            self.fig.canvas.draw_idle()

        # 连接点击事件处理器（仍然保留点击暂停功能，只是不显示提示文本）
        self.fig.canvas.mpl_connect('button_press_event', toggle_pause)

        # 创建动画
        self.ani = animation.FuncAnimation(
            self.fig, animate, frames=self.num_of_points_measured, interval=10, blit=False
        )

        # 图例横向排列在图表中间正上方
        # 使用bbox_to_anchor和loc参数控制位置，ncol设置列数使图例横向排列
        self.ax.legend(loc='upper center', bbox_to_anchor=(0.5, 1.15),
                       ncol=5, frameon=True)

        # 调整布局并显示，增加顶部边距避免图例被截断
        plt.tight_layout(rect=[0, 0, 1, 0.95])
        plt.show()

        # 取消注释以保存高分辨率动画
        # self.ani.save('movement_trajectory.gif', writer='pillow', dpi=200)


# 示例执行
if __name__ == "__main__":
    walker = RandomWalker(num_of_points_measured=200, speed=10.0, time_interval=1)
    walker.new_walk()
    walker.visualize_path()
