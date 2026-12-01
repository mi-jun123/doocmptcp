# 双通道评分演示

此演示读取两个通道的评分并选择较高者，没有加载 DDQN 模型，也不控制真实设备。

- `network_data.csv`：整理前保留的1000行演示数据，内容不变。
- `generate_data.py`：随机或趋势模拟数据生成器，默认输出 `generated/network_data.csv`。
- `viewer.py`：Tkinter界面，默认读原始 CSV，`--data` 可指定新文件。

```powershell
python demos/dual_channel/generate_data.py
python demos/dual_channel/viewer.py
python demos/dual_channel/viewer.py --data demos/dual_channel/generated/network_data.csv
```

命令示例从项目根目录执行，脚本默认路径本身与工作目录无关。GUI需要Tkinter、Matplotlib、pandas，生成器需要NumPy。

名为 `real` 的评分也是模拟公式生成的，不是实测真值。原计数逻辑会在趋势模式中递增 `samples`，打印条数可能与实际写入行数不同；本次保留该逻辑，以CSV实际行数为准。
