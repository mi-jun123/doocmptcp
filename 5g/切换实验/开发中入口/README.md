# 206自动入口：开发状态

`run_on_206.py`为“从206经管理网SSH控制204”的新增入口，使用Python标准库和系统SSH。此前已完成22项本地检查中的相关测试，但用户中断上轮时没有部署到设备，也没有板端运行验证。

本目录通过链接保留开发位置，不把它混入主流程的已部署代码副本：

- [run_on_206.py开发源码](../../deployment/rk3588/switching_experiment/run_on_206.py)
- [复用的run_switch_test.py](../../deployment/rk3588/switching_experiment/run_switch_test.py)

当前按[206与204操作指令](../01_206与204操作指令.md)使用已部署的双板手动入口。后续若继续开发自动入口，应先完成部署、真实板端运行和回滚验证，再更新此状态。
