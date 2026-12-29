# Windows 工作台开发与验证

## 运行入口

| 环境 | 程序与目录 |
| --- | --- |
| 源码工作区 | 以仓库根目录为起点，先初始化 `.venv`。运行 `Start-BeeBridge.bat`，或按需选 `Start-BeeBridge-DeepSeek.cmd` |
| Windows 离线发行包 | 完整解压到可写的新目录，双击 `BeeBridge.exe`，等启动中心就绪。下文的应用根目录对应发行包的 `workbench`，模拟程序在 `lab` |
| 启动中心源码 | 完成安装后，从源码根目录执行 `.\.venv\Scripts\pythonw.exe .\scripts\desktop_launcher.pyw`。它使用 DeepSeek 预设，但不会自动替用户授权远端分析 |

使用启动器显示的 127.0.0.1 地址。工作台和目标应用需要运行在同一个解锁的 Windows 登录会话，权限级别一致。只在可信个人电脑上使用本机免密模式。不要将本机工作区直接对外转发。

```powershell
# 把端口换成终端显示的端口
Invoke-RestMethod -Uri http://127.0.0.1:8100/api/health |
    Select-Object status, version, console_scope, desktop_batches_enabled
```

Windows 主入口预期返回 `ok`、`main` 和已开启的桌面批次能力。练习入口只开放自身需要的功能。如果看不到批量填报，先检查入口、构建版本和浏览器缓存。

## 数据从哪里来

源码树的 `examples/desktop` 包含一张合成运费工作簿、单笔运费与抽样检验两个 JSON 样例。离线发行包下的同名文件位于 `lab/examples`。表格限 10 MiB、1,000 行、50 列，隐藏数据默认排除，公式不计算。保留编号中的前导零，建议使用文本列。

将测试台切到“运费结算”使用 `alternate.json`，切到“抽样检验”使用 `quality.json`。单笔模式在导入后恢复仅预检。目标留空时，可选择仅填写、保存并独立核账，或在有唯一可核实按钮的表单中点击并核对回执。先核实本轮窗口允许连续新增，避免在覆盖式表单中批量保存。

## 从文件到业务结果

1. 读取工作簿并登记目标。修改或清空标题行后必须重新读取列名，切换页面不会恢复旧列映射。改选无效文件会清除旧输入。
2. 预检将批次绑定到工作表、配置、窗口和金额门槛。筛选只改变视图，确认作用于全部符合条件的行。敏感控件、只读控件和命名视觉输入区不参加自动批量映射。
3. 取行时重新核对单号与历史占用。已经处理、正在处理、被驳回或内容冲突的单据不能通过重导绕过检查。同一登记的单笔记录也参与复核。
4. 金额达到本机门槛时等待人工决定。批准可能立即执行当前行，其余行按工作台提示确认继续。刷新和只读查询不会替操作员提交下一行。
5. 每次只有一行在执行。暂停、取消只能影响还没派发的动作。执行中断后，对没有可靠结果的单据保留现场，查原单和独立列表，勿直接重投。

本机的工作簿草稿随当前标签页保留。已开始批次、参与映射的字段、审批与核验记录保存在当前安装目录的运行数据中。新安装目录不继承旧历史。

## 独立练习

在已经初始化的应用根目录启动以下脚本。使用本次终端打印的地址和本轮合成样本，结束前核对未决记录，再退出本轮服务。

| 启动脚本 | 练习范围 |
| --- | --- |
| `Start-Orders.bat` | 标准订单的百行预检、审批、冻结、只读核验和结果导出 |
| `tests/manual/Start-D1-Practice.cmd` | 在专用窗口标定字段、填入一张表单，人工保存后回到交接记录查账 |
| `tests/manual/Start-D14-Practice.cmd` | 编辑、保存和发布订单流程，用隔离账套复核 |
| `tests/manual/Start-D15-Practice.cmd` | 在 TEACH 窗口逐项示范，复核草稿，在 REPLAY 窗口用新单验证 |
| `tests/manual/Start-D16-Practice.cmd` | 从桌面、Excel 或本机网页转录到发运工作台 |
| `Start-NoCode.bat` | 对专用的测试副本录制、预览和查账 |

发运录制练习会核对 FormLab Pro 的已审核文件摘要。它需要与当前版本匹配的发行版程序，源码目录旁的 `lab/FormLabPro.exe` 或 `FormLab-Pro/FormLabPro.exe`。自行编译生成的可执行文件摘要可以不同，不要修改验证常量来绕开校验。自行编译的测试台可直接用于主工作台普通运费填报。

## 可选的视觉与角色协作

DeepSeek 模式共用一把图文密钥。先在「设置 → 模型配置」配置并保存，再分别测试文本和视觉能力。自动视觉识别是独立开关，默认关闭。开启后重新选择并识别窗口，在原生交互控件不超过 6 个时，可将本机重绘的无文字布局图和区域位置发送至远端，原始截图留在本机。其他单独授权的图像分析以界面提示为准。

六角色协作需要在桌面任务中另行授权。模型可建议下一步观察或复核，执行器仍需检查写入范围、控件和原单。外部调用需要联网并可能产生费用。本地运费演示无需远端模型。

## 回归测试

以下检查在新建的本机测试环境中运行。桌面填报测试覆盖解析、同号冲突、金额边界与批次恢复。浏览器检查需要已安装 Chromium。不要在真实业务目录中运行测试。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p "test_excel_desktop.py"
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p "test_desktop_queue.py"
.\.venv\Scripts\python.exe -B -X utf8 apps/ops_console/frontend/test_excel_source.py
.\.venv\Scripts\python.exe -B -X utf8 apps/ops_console/frontend/test_workbench.py
.\.venv\Scripts\python.exe -B -X utf8 apps/ops_console/frontend/test_catalog.py
.\.venv\Scripts\python.exe -B -X utf8 apps/ops_console/frontend/test_tutorial.py
.\.venv\Scripts\python.exe -B -X utf8 apps/ops_console/frontend/test_vision_settings.py
```

检查运费样例时，原表第 4 行触发等额审批，第 5 行触发超额审批。批准前者、驳回后者，目标模拟账本应仅有 TR-911、TR-912、TR-913、TR-915 各一笔。第 7 行跟随首单，第 8、9 行同号冲突，第 10 行是公式。再次导入相同表格时，不应再有可执行行。
