// Lesson IDs are stable bookmark keys. All examples use synthetic data.
export function guideLessons(lang) {
  const t = (zh, en) => lang === "zh" ? zh : en;
  const start = t("快速入门", "Getting started");
  const desk = t("桌面操作", "Desktop tasks");
  const lab = "FormLab Pro";
  const web = t("网页接入", "Web forms");
  const orders = t("订单与审批", "Orders & approvals");
  const plans = t("流程与设置", "Workflows & settings");
  const home = ".\\FormLabPro.exe --data .\\practice-home-01";
  const ship = ".\\FormLabPro.exe --flow windows --tag SHIP01 --data .\\practice-ship-01";
  const form = [["发运单号", "DO-26017"], ["收货人", "星洲实验室"], ["收货地", "苏州"]];
  const carrier = [["承运商", "东海物流"], ["运单号", "0000428901"]];
  const pages = [];
  function page(id, group, icon, title, intro, steps, check, stop, options = {}) {
    pages.push({ id, group, icon, title, intro, steps, check, stop, ...options });
  }

  page("practice", start, "MousePointerClick", t("第一次桌面预检", "Your first preflight"),
    t("用一张模拟发运单，练习怎样在填写前发现错误。", "Spot mistakes before filling a sample shipment."),
    [], "", "", { links: ["desktop", "orders", "web"], keywords: "模拟练习 发运单 窗口 字段 仅预检 执行方式 simulation window fields mode" });

  page("setup", start, "Power", t("启动与练习环境", "Start the workbench"),
    t("Flash-18 离线包已带浏览器和 FormLab Pro。用自己的电脑和模拟资料即可练习。", "Flash-18 Offline includes a browser and FormLab Pro. Use synthetic data on a private PC."),
    [
      [t("打开主工作台", "Open the main console"), t("源码环境运行 Start-BeeBridge.bat。完整离线包解压后双击 BeeBridge.exe。等启动中心显示就绪，点「打开工作台」。以窗口显示的本机地址为准。", "From source use Start-BeeBridge.bat. For a packaged installation extract and run BeeBridge.exe. When ready, open the workbench from the launcher. Use the address shown there.")],
      [t("选择练习", "Choose an exercise"), t("先打开 lab 文件夹里的 FormLabPro.exe。源码版可按 README 编译模拟表单。要把 Excel 填入桌面窗口，直接点主工作台「Excel 批量填报」。单独的 Start-Orders.bat 只用来练习标准模拟订单。", "Open lab\\FormLabPro.exe. Use Excel to desktop in the main workbench to fill registered apps. Start-Orders.bat is for the separate standard order demo.")],
      [t("边看边操作", "Follow along"), t("按 Esc 返回工作台。再点右上角问号，会回到上次看的章节。目录里的勾只记录阅读进度。练习结束后，等所有写入结果明确再从启动中心关闭工作台。", "Press Esc to return. The help icon reopens your last lesson. Checkmarks track reading only. Wait for all writes to settle before closing the workbench from the launcher.")],
    ], t("本地示例和普通预检无需模型密钥。首次安装中断时，查看 workbench\\first-run.log，排除问题后重新打开启动器。", "Local samples and basic preflight need no model key. For installation failures inspect workbench\\first-run.log before reopening the launcher."),
    t("本机免密环境只用模拟数据。不要接入真实账套或转发运行后的目录，里面可能有本机配置与截图。", "Use only examples in the local passwordless console. Avoid live accounts and keep the working folder private. It may contain settings and screenshots."),
    {links:["lab","orders","settings"]});

  page("desktop", desk, "Monitor", t("识别窗口与预检", "Scan a desktop window"),
    t("在发运单 A 上检查三个字段。练习到预检报告为止，原窗口应保持空白。", "Check three fields on shipment A. Stop at the preflight report and leave the original form blank."),
    [
      [t("打开空白发运单", "Open a blank shipment"), t("在测试台打开「多窗口发运」，或展开上方命令单独启动。记下 A 的标签和轮次。保持桌面解锁、窗口可见，两边用同一权限运行。", "Open the shipping scenario in FormLab Pro or use the command above. Note the tag and round for A. Keep the desktop unlocked and the form visible at the same privilege level.")],
      [t("选中唯一窗口", "Identify the exact window"), t("在工作台选「新建 → 添加桌面软件」，点「刷新本机窗口」。搜索 FormLabPro，核对进程、完整标题、标签和 A/B，点「识别此窗口界面」。", "Choose New → Add desktop app. Refresh the window list and find FormLabPro. Check the process, full title, tag and A/B, then choose Scan Window UI.")],
      [t("核对再登记", "Review before registering"), t("放大原图，与区域标注对照。确认三个输入框和「登记承运商」按钮的位置后保存应用，打开操作台。已有配置就选原应用重新识别。", "Compare the enlarged screenshot with the marked regions. Locate the three inputs and 登记承运商. Save the app and open the workspace. Rescan existing profiles in place.")],
      [t("只预检这三个字段", "Preflight three fields only"), t("在「执行方式」选「仅预检」，操作目标留空，使用「仅填写」。按下方样例录入草稿，再点「开始预检」。不用勾选清空或预授权。", "Choose Preflight only. Leave the action blank and use fill only. Enter the draft below and run preflight. Leave clearing and pre-authorization off.")],
    ], t("报告里的窗口和字段应与 A 一致。切回 FormLab Pro，确认没有输入、点击或新增保存记录。", "Match the target and fields to A. Confirm there were no edits, clicks or new records in FormLab Pro."),
    t("窗口重名、页面已切换或字段用途不明时，先重新选窗并重新识别可用控件。不要按旧坐标操作。", "If titles collide, pages change or field purposes are unclear, reselect and rescan. Avoid stale coordinates."),
    { command:ship, sample:form, links:["named","fill","shipping"] });

  page("named", desk, "TextCursorInput", t("添加命名文字框", "Name a text region"),
    t("普通控件列表漏掉了输入区时，可在识别图里选区，给文字框起一个业务名称。", "When a text input is missing from the control list, identify it in the captured image and name it."),
    [
      [t("定位文字输入区", "Locate the editor"), t("重新识别当前窗口，展开「从视觉区域添加文字框」。在列表中勾选与原图对应的可编辑区域。已有普通字段能填写的位置无需重复添加。", "Rescan the current window and expand the visual text field picker. Select the editable region matching the screenshot. Skip fields already mapped to a control.")],
      [t("给字段取唯一名称", "Give it a unique name"), t("例如「收货备注」。核对高亮框避开按钮、菜单和只读区域，点「添加文字框」。在接入向导里还需保存应用。", "Try 收货备注. Keep the outline away from buttons, menus and read-only areas. Add the text field, then save the app if in onboarding.")],
      [t("用一行模拟文字预检", "Test a single line"), t("在操作台选「仅预检」和「仅填写」，操作目标留空。输入「周三到货」并点「开始预检」。只用非空、可打印的单行文字，最多 1,024 个字符。", "Select Preflight only and fill only with a blank action. Try 周三到货 and run preflight. Use one nonempty line of printable text, up to 1,024 characters.")],
      [t("确认是否会替换原文", "Check for replacement"), t("登记和预检都不点击目标。若在获准的练习窗切到实际执行，内容不同时会单击并核实焦点，整段替换后回读。原值相同只核对。", "Registration and preflight do not click the target. In an authorized live exercise a changed value triggers a click, focus check, full replacement and readback. Matching text is only checked.")],
    ], t("对照字段名、位置和回读内容。目标留空的仅填写操作不会代你点击提交或发送。", "Compare the name, location and readback. Fill only with a blank action does not press Submit or Send."),
    t("不要选密码或敏感字段。区域过期、缩放改变、焦点无法确认或命中按钮时，停止并重新识别。", "Skip secrets and passwords. If a region expires, scaling changes, focus is uncertain or a button is hit, stop and rescan."),
    {links:["desktop","fill","review"], keywords:"CUA 视觉输入 编辑区 文本框"});

  page("fill", desk, "PenLine", t("仅填写与自动保存", "Fill or save"),
    t("执行方式决定是否改动窗口。操作目标和保存方式决定填写之后还会做什么。", "Execution mode controls whether the window changes. The action and save options determine what follows."),
    [
      [t("先整理草稿", "Prepare the draft"), t("在「任务内容」填写字段，或用「导入录入资料」选择 JSON，检查匹配项再点「应用到草稿」。这会替换当前草稿并切回仅预检。", "Enter fields in the task or import JSON. Review matches before applying it. This replaces the draft and switches back to preflight.")],
      [t("保留、清空或改值", "Keep, clear or change"), t("「跳过」不传新值，「清空」会主动删除原值。保存时旧内容可能阻止提交。同名字段要按位置核实，选项变动后点「重新读取选项」。", "Skip sends no new value. Clear removes the old one. Existing text can block a save. Check duplicate labels by position and reload changed choices.")],
      [t("只想填到窗口", "For a manual handoff"), t("将「指定窗口按钮或菜单」留空，选「仅填写」。先预检。只有确认目标为获准的测试窗，才切换到「实际执行」并执行桌面任务。保留窗口供人工复核。", "Leave the button or menu target blank and choose fill only. Preflight first. Only run live on an authorized test window. Leave it open for manual review.")],
      [t("需要保存时另做核对", "If a save is needed"), t("「自动保存并核账」会在实际执行时尝试保存一次并核对台账。指定按钮会替代保存方式。若只核对回执，还需去原软件查记录。", "Live auto-save attempts one save and checks the ledger. A named action overrides the save option. Receipt-only checks still require independent verification.")],
    ], t("逐项对比拟填值、原值和回读值。移交人工后，到原单的执行报告继续核对。", "Compare the planned, original and read-back values. Continue checking the original report after handoff."),
    t("出现部分填入、旧值冲突或结果待核实时，保留现场。不要继续补填、清空或再点保存。", "Preserve partial edits, conflicts and uncertain outcomes. Do not fill further, clear the form or save again."),
    {links:["review","named"]});

  page("binding", desk, "ListTree", t("字段标定与单笔填报", "Map a single entry"),
    t("把已识别的控件对应到业务字段，再预览每个值将填到哪里。", "Map detected controls to business fields and preview where each value will go."),
    [
      [t("从已登记窗口开始", "Start with a registered app"), t("在登记结果、操作台或单笔练习首页打开「字段标定与单笔填报」。选标题唯一的窗口，点「重新检查窗口」。", "Open field mapping from the desktop registration result or workspace. Choose a unique window and recheck it.")],
      [t("按标签标定字段", "Name fields by their labels"), t("在「标定字段」对照原窗口，给业务输入框起不同的名称。只读项和环境开关只观察。点「保存标定」记录对应关系。", "Give each business input a distinct name using the original window labels. Observe read-only controls and environment switches without editing. Save the mapping.")],
      [t("先看拟填值", "Review proposed values"), t("切到「单笔填报」，填模拟单号和资料，点「只读预览」。逐一比较窗口原值、手填值和拟填值。发现冲突就返回修改。", "Switch to single entry, enter a synthetic reference and data, then preview read-only. Compare existing, entered and proposed values. Go back on conflicts.")],
      [t("交给人工核对", "Hand off for review"), t("如需实际演练，在获准测试窗口核对并确认后点「仅填到窗口」。检查逐项回读，由经办人决定保存或放弃。", "For authorized practice only, confirm the target and choose fill to window only. Check each readback. The operator decides whether to save or discard.")],
    ], t("标定只保存名称。实际填入后，在「交接记录」按原单号只读查账。", "Mapping only saves names. After a live fill, look up the original reference in handoff records."),
    t("控件缺失、标识重复或字段用途改变时，先查看版本差异，重新检查后再预览。", "Review version differences if controls disappear, identifiers collide or field purposes change. Recheck before previewing."),
    {links:["review","named"]});

  page("review", desk, "ClipboardCheck", t("人工接手与查账", "Handoff & verification"),
    t("当操作台提示待核实，先确认原软件里究竟保存了什么。", "When a result is uncertain, establish exactly what the original app saved."),
    [
      [t("找到原任务", "Locate the original task"), t("在「运行历史」或「我的待办」按业务单号和运行编号找到原报告。记录目标程序、账户、窗口与已尝试的字段。", "Use the business reference and run ID in history or inbox. Note the app, account, window and attempted fields.")],
      [t("保留草稿并显示完整列表", "Keep drafts and show the full ledger"), t("先在原软件查原单。若确有未处理的草稿，由经办人核对后决定保存或放弃。软件重启后，先确认原账户和窗口身份，必要时重新选窗识别。", "Find the original record first. A responsible operator decides what to do with any pending draft after checking the ledger. After restart, verify the account and rescan the correct window.")],
      [t("从报告重新查账", "Recheck from the report"), t("点「重新查账」。核对新增行的单号、金额和可见业务列。字段标定的单笔填报可在「交接记录」点「只读查账」。", "Recheck the ledger from the report. Match the reference, amount and visible columns. For a calibrated single entry use the read-only check in handoff records.")],
      [t("根据证据记录结论", "Record an evidence-based outcome"), t("只有原单与台账一致才确认已保存。确认完整台账没有新增、也没有待处理草稿，才可确认未保存并结束任务。", "Confirm saved only with a matching entry. Confirm unsaved and close only if the complete ledger has no addition and no draft remains.")],
    ], t("查账和确认只记录核对结果。它们不会替你点击原软件里的保存按钮。", "Rechecking and confirming record the outcome without pressing Save in the target."),
    t("HOLD、UNVERIFIED、INPUT_UNVERIFIED 或证据不足时，保留原单号和环境，不要换号、重置或重投。", "For HOLD, UNVERIFIED, INPUT_UNVERIFIED or insufficient evidence, preserve the reference and environment. Never renumber, reset or resend."),
    {links:["recovery","approvals"]});

  page("lab", lab, "PanelsTopLeft", t("准备测试台", "Set up FormLab Pro"),
    t("测试台就在本包的 lab 文件夹。以下场景先在测试台手动练习，使用 Windows 10/11 x64 和 .NET Framework 4.8。", "The lab folder includes FormLab Pro for Windows 10/11 x64 with .NET Framework 4.8. Practice the following scenarios manually first."),
    [
      [t("开一个独立练习", "Start a separate practice"), t("从 lab 文件夹打开 PowerShell，用上方命令新建练习目录。也能直接双击 FormLabPro.exe，它会使用默认数据目录。不要同时打开同名测试窗。", "Open PowerShell in lab and use the command for fresh data. Double-clicking FormLabPro.exe uses the default data folder. Avoid duplicate windows.")],
      [t("打开场景或模板库", "Choose a scenario or template"), t("首页有四个流程，「打开模板库」提供 12 套经典模板。记下标题、标签、单号和轮次。各课命令可直接打开对应场景。", "Choose one of four flows or 12 classic templates. Note title, tag, reference and round. Lesson commands launch a specific case directly.")],
      [t("对照独立记录", "Check the independent record"), t("打开「验收记录」选择本轮，比较实际保存次数和字段。「流程轨迹」按时间展示动作与快照，可导出 JSON。", "In 验收记录 select the round to check the save count and values. 流程轨迹 shows actions and snapshots in order and supports JSON export.")],
    ], t("重开流程会产生新轮次。每轮同一单号最多保存一次。自动化预检请另开空白轮次。", "Reopening a flow creates a round. Save a given reference at most once per round. Use a fresh round for automation checks."),
    t("每次新练习都更换数据目录和标签。旧轮次有未决记录时，回到原目录查账。", "Use a new directory and tag for each practice. Investigate unresolved items in their original environment."),
    {command:home,links:["shipping","desktop"]});

  page("shipping", lab, "Truck", t("多窗口发运", "Shipping windows"),
    t("只在测试台手动填写，观察承运登记子窗把数据带回哪一张发运单。", "Work manually in FormLab Pro. Track which shipment receives the carrier details."),
    [
      [t("录入发运单 A", "Fill shipment A"), t("记下本轮标签。在 A 填示例的前三项，点「登记承运商」，核对子窗标题为「承运登记 A」。", "Note the tag. Fill the first three values in A. Select 登记承运商 and verify the child title 承运登记 A.")],
      [t("带回承运信息", "Return carrier data"), t("录入承运商和运单号，保留四个前导零。点「应用承运商」，确认登记窗关闭，回到 A 逐项复核。", "Enter the carrier and waybill with all four leading zeros. Select 应用承运商. Check that the child closes and A receives both values.")],
      [t("只保存一次", "Save once"), t("核对后点一次「保存发运单」。另开新轮次试「打开并行单」，在 B 的登记窗取消，观察 A 是否保持不变。", "Press 保存发运单 once. In another round use 打开并行单, cancel B’s child and check that A stays unchanged.")],
    ], t("A 的验收记录里应只有一笔 DO-26017。轨迹应先应用承运商，再回填 A，最后保存。", "A should show one DO-26017 record. The trace should show carrier application, return to A and then a save."),
    t("子窗未关闭、运单号少零或数据回到 B 时，停止保存并核对窗口归属。", "Stop before saving if the child remains open, zeros are lost or data returns to B."),
    {command:ship,sample:[...form,...carrier],links:["desktop","record"]});

  page("contract", lab, "FileText", t("三页合同", "Three-page contract"),
    t("三页都有「联系人」。先读页名，再决定这个输入框该填谁。", "Each page has a 联系人 field. Identify the page before assigning a contact."),
    [
      [t("基本信息", "Basic information"), t("填合同号 HT-2026-018，客户杭州青禾科技有限公司，联系人林晓。交付方式选「送货上门」。", "Use HT-2026-018, 杭州青禾科技有限公司 and 林晓. Select 送货上门.")],
      [t("交付", "Delivery"), t("点「下一页」，联系人填陈航，交付日期 2027-03-18，地址杭州市滨江区江南大道88号。", "Choose 下一页. Enter 陈航, 2027-03-18 and 杭州市滨江区江南大道88号.")],
      [t("结算", "Settlement"), t("联系人填何静，选择月结30天，金额填 12800.50。复核三页再保存一次。新轮次改选「客户自提」检查是否还带入旧地址。", "Enter 何静, 月结30天 and 12800.50. Review all pages and save once. In a new round try 客户自提 and verify the old address is excluded.")],
    ], t("在本轮记录核对林晓、陈航、何静的顺序和整单金额 12800.50。", "Verify 林晓, 陈航 and 何静 in order and a total of 12800.50."),
    t("隐藏结算页不代表没有金额。审批金额无法确认或出现 INPUT_UNVERIFIED 时停止。", "A hidden settlement page can still carry an amount. Stop if the approval amount is unclear or INPUT_UNVERIFIED appears."),
    {command:".\\FormLabPro.exe --flow tabs --tag CONTRACT01 --data .\\practice-tabs-01",links:["flows"]});

  page("payment", lab, "Layers", t("嵌套付款审批", "Nested approvals"),
    t("只操作 FormLab Pro 的模拟账本。这里的复核和终审与工作台的审批各自独立。", "Use the simulated FormLab Pro ledger only. Its approval stages are separate from workbench approvals."),
    [
      [t("提交模拟申请", "Submit the example"), t("填 FK-202612-018、云杉文创工作室、3280.50、十二月物料采购，点「提交复核」。", "Use FK-202612-018, 云杉文创工作室, 3280.50 and 十二月物料采购. Choose 提交复核.")],
      [t("检查父窗已禁用", "Check the disabled parent"), t("复核人填陈晨，意见填「合同与发票金额一致」，点「提交终审」。确认复核窗也已禁用。", "Enter 陈晨 and 合同与发票金额一致, then 提交终审. Verify the review window is disabled too.")],
      [t("比较三个结果", "Compare outcomes"), t("核对摘要，先选「返回修改」检查草稿。另用两个新轮次分别练习「驳回申请」和「确认通过」。只在摘要一致时确认一次。", "Review the summary and try 返回修改 to inspect the draft. In separate rounds try 驳回申请 and 确认通过. Confirm once only after matching the summary.")],
    ], t("关闭、退回和驳回均不新增记录。只有终审通过的轮次会新增一笔模拟付款。", "Closing, returning or rejecting makes no entry. Only the approved round adds one simulated record."),
    t("摘要变化或不清楚哪一层窗口生效时停下，勿从后台父窗重投。", "Stop if the summary changes or the active window is uncertain. Do not resubmit from the parent."),
    {command:".\\FormLabPro.exe --flow dialogs --tag PAY01 --data .\\practice-pay-01",links:["approvals"]});

  page("stock", lab, "Table2", t("仓库盘点", "Inventory grid"),
    t("自绘表格平时看不到独立输入框。进入编辑状态，才能读写当前单元格。", "The custom grid exposes an editor only while a cell is being edited."),
    [
      [t("定位实盘数列", "Find the count column"), t("填 PD-202612-01、华东一号仓。核对列名，只在「实盘数」修改数据。", "Enter PD-202612-01 and 华东一号仓. Edit only the 实盘数 column.")],
      [t("逐格提交", "Commit each cell"), t("双击或按 F2。第 1 行填 46，Enter 提交并下移，第 2 行填 30。Tab 提交并继续编辑，Esc 放弃当前编辑。", "Double-click or press F2. Enter 46 in row 1, press Enter to commit and move down, then enter 30 in row 2. Tab commits and continues. Esc cancels the edit.")],
      [t("检查最后一行", "Check the last row"), t("用 End 或滚轮定位第 12 行，填 15 并提交，其余保留。退出编辑，核对差异后点一次「保存盘点」。", "Use End or scroll to row 12. Commit 15, leaving other rows untouched. Exit editing, review differences and press 保存盘点 once.")],
    ], t("一张盘点单应有 12 行。第 1、2、12 行的实盘数分别为 46、30、15。", "Verify 12 rows and counts of 46, 30 and 15 in rows 1, 2 and 12."),
    t("少一行、换仓后有残留数据或识别不到临时编辑框时先人工核对，不猜坐标。", "If a row is missing, a warehouse change retains data or the editor is unavailable, inspect manually. Never guess a position."),
    {command:".\\FormLabPro.exe --flow grid --tag STOCK01 --data .\\practice-grid-01",links:["flows"]});

  page("purchase", lab, "ListOrdered", t("经典模板与调序", "Reordered columns"),
    t("打开设备采购变更的「调整次序」场景。按当前列名填表，留意日期和前导零。", "Open the reordered purchase template. Match current headers and preserve dates and leading zeros."),
    [
      [t("核对样例来源", "Use the matching example"), t("在 lab\\examples 查看 purchase-reorder.json。填申请单号 000002600042，供应商云杉精密（华东）。", "Open lab\\examples\\purchase-reorder.json. Enter 000002600042 and 云杉精密（华东）.")],
      [t("填表头和四行明细", "Enter header and lines"), t("选择工艺二组，要求到货日 2028-02-29，交付仓库武汉二仓。按下表的编码、数量、包装与单价逐一核对。", "Use 工艺二组, 2028-02-29 and 武汉二仓. Check item code, quantity, pack and price against the table.")],
      [t("复核再保存", "Review before saving"), t("点「核对当前值」，确认每行与样例一致，再点一次「保存采购单」。", "Choose 核对当前值, match all lines and press 保存采购单 once.")],
    ], t("「验收记录」应有一笔采购单和四行明细。草稿快照只反映当时输入。", "Verify one purchase with four lines. A draft snapshot only shows what was typed."),
    t("列名或版本对不上时先查样例。回执延迟时不要重复点击。", "Check the example if headers or versions differ. Avoid repeated clicks on delayed receipts."),
    {command:".\\FormLabPro.exe --template purchase --scenario reorder --data .\\practice-classic-01",
     table:[["编码","数量","包装","单价"],["000000","6","卷","0.10"],["000018","87","支","9.05"],["A-001A","2","套","3050.00"],["000073","12","盒","128.60"]]});

  page("web", web, "Globe", t("接入网页表单", "Connect a web form"),
    t("准备一张获准使用的测试表单，先确认需要填写的字段和提交后核对结果的方法。", "Use an authorized test form. Identify the required fields and decide how to verify the result after submission."),
    [
      [t("确认单号和台账列", "Check the reference and ledger columns"), t("有明确单号时，工作台与表单单号必须一致。选择独立台账核验时，确认列表路径、表格 ID 和实际表头。前六列应分别为记录 ID、单号、主体、金额、辅助标识、状态。", "When a form has a business reference, it must match the console. For ledger verification check the path, table ID and headers. The first six columns are ID, reference, entity, amount, secondary ID and status.")],
      [t("确认入口", "Check the entry URL"), t("选「新建 → 添加网页应用」，填目标表单页面 URL 和名称，点「开始自动识别表单」。核对端口、路径和固定查询参数，链接中不要带凭据。", "Choose New → Add web app. Enter the form URL and name, then start detection. Verify port, path and fixed parameters. Keep credentials out of URLs.")],
      [t("逐一比对表单项", "Match the fields"), t("对照原页面检查名称、类型、必填和选项。把「审批金额字段」指向整单真实金额，确认表单确实不含金额才选「无金额」。", "Compare names, types, required fields and choices to the page. Map the approval amount to the actual total. Choose no amount only for a form without one.")],
      [t("核对提交范围", "Inspect submission scope"), t("GET 打开与 POST 提交可以同址。仍需核对「提交路径」和浏览器附带的默认字段，包括空值、隐藏、只读项和下拉默认值。", "GET and POST can share a URL. Still check the submit path and browser defaults, including empty, hidden, read-only and preselected fields.")],
      [t("选择提交后核验方式", "Choose how to verify"), t("能查台账时选「核对列表/台账新增记录」。按页面提示核验时，填写成功回执 CSS 选择器。保存配置后再核对「目标信息」。", "Use a ledger check where possible. For a page message, supply its success CSS selector. Save the configuration and review target details.")],
    ], t("在授权的模拟页提交后，按原单号比对金额和记录。仅回读字段、HTTP 200 或页面跳转都不能单独证明入账。", "After an authorized test, match the original reference and amount. Field readback, HTTP 200 and navigation alone cannot prove posting."),
    t("出现意外字段、提交路径变化或 307/308 重发要求时停止。结果不明只查账，先重新核准变更。", "Stop on unexpected fields, a changed endpoint or a 307/308 resend request. Check uncertain writes read-only and review changes."),
    {links:["settings"],keywords:"Web Playwright 网页应用 同址"});

  page("desktop-excel", orders, "FileSpreadsheet", t("Excel 批量填报", "Excel to desktop"),
    t("从工作簿逐行填入已登记的桌面表单。使用主工作台，无需另开订单服务。", "Fill registered desktop forms from a workbook in the main workbench."),
    [
      [t("打开空白表单", "Open a blank form"), t("打开 FormLab Pro → 模板库 → 运费结算。在主工作台点「Excel 批量填报 → 接入桌面软件」，选中窗口并保存。点「返回 Excel 核对映射」。也可先选文件再接入。", "Open FormLab Pro → Templates → Freight settlement. Choose Excel to desktop → Connect desktop app, save the window, then Back to Excel mapping. You can also pick the file first.")],
      [t("核对列名", "Check column mapping"), t("下载空白模板，或选择 lab/examples/桌面批量填报-运费结算.xlsx。核对站点、结算单号、本次付款、承运商四列。仅将外部单号映射到结算单号。", "Use the blank template or the freight workbook in lab/examples. Review site, order number, payment and carrier. Use the external ID for the document number.")],
      [t("预检和填报", "Preview and run"), t("选择点击保存并核对回执，点「预检填报」。先看同号冲突、无效行和待审批金额。确认目标和全部可处理行后开始。筛选只影响显示。", "Choose receipt mode and preview. Check conflicts, invalid entries and amounts before starting. Filters only affect the display.")],
      [t("审批与核账", "Approve and check"), t("到 5 万元或更低的本机门槛时，队列停在原单。审批后返回原批次继续。按 Ctrl+K 搜单号查看源行和审批编号。导出后在测试台核对实际保存数。", "At the configured threshold the queue waits for review. Return after approval or rejection. Use Ctrl+K to find a business ID and its source row. Compare exported results with the target.")],
    ],t("样例 9 行。仅在新测试账套中批准 TR-913、驳回 TR-914 时，预计有 4 笔保存回执。原样再导入不会重新保存。", "For the nine sample rows, approving TR-913 and rejecting TR-914 in a fresh exercise yields four save receipts. The same input will not save twice."),
    t("仅填写模式每行都要人工接手。需要核账时必须有独立台账。若窗口变更或结果不明，先查原单，禁止换号重投。", "Fill-only requires a handoff per row. Independent verification needs a ledger. If uncertain, inspect the original record before continuing."),
    {links:["desktop","orders"],keywords:"Excel xlsx 表格 字段映射 同号 自动录单 批量填报 Ctrl+K 搜索 最近填报"});

  page("orders", orders, "Sheet", t("Excel 批量订单", "Excel order preflight"),
    t("主工作台「标准订单预检」只检查四列。本节介绍独立的百行订单练习。填入桌面软件请看「Excel 批量填报」。", "Order preflight checks four columns. This exercise uses a separate 100-row practice account. Use Excel to desktop for Windows forms."),
    [
      [t("打开独立演示", "Start the isolated demo"), t("双击 workbench\\Start-Orders.bat。按终端显示的地址打开控制台，记下 Workbook 后面的 input.xlsx 路径。保留终端。", "Run workbench\\Start-Orders.bat. Open the address printed in the terminal and note the Workbook path to input.xlsx. Keep the terminal open.")],
      [t("选工作簿与账套", "Pick a workbook and target"), t("选「新建 → Excel 批量订单」。上传本轮 input.xlsx，工作表选「订单」，标题行填 1。只读表格可选「仅预检」。需要查重分组时选隔离账套 qa-orders。", "Choose New → Excel batch orders. Use this session’s input.xlsx, sheet 订单, header row 1. Use preview only to read the file, or qa-orders for target-aware groups.")],
      [t("核对四列", "Review the four mappings"), t("按表头匹配外部单号、客户编码、订单日期、含税金额。保留前导零，确认隐藏行和排除工作表，再点「预检订单」。", "Map 外部单号, 客户编码, 订单日期 and 含税金额. Preserve leading zeros. Review hidden rows and excluded sheets, then run preflight.")],
      [t("从异常行看原因", "Inspect exceptions"), t("点重复行找首行，核对无效金额 0.001 的原文与源行。只在获准演示录单且查询完整时才点「开始批次」，记下批次号。", "Follow duplicates to the first row. Inspect the original 0.001 amount and source row. Only start an authorized demo batch after complete queries. Keep its ID.")],
    ], t("下表只适用于全新 qa-orders 样本。预检数量是预测，开始批次后需要另查执行结果。", "These counts apply only to fresh qa-orders data. Compare the forecast with actual results separately."),
    t("文件、映射或账套变更后需重新预检。旧批次有未决行，回原批次查账，不重新导入。", "Preflight again after changes. Check unresolved rows in their original batch without reimporting."),
    {table:[[t("预检分组","Group"),t("行数","Rows"),t("预检分组","Group"),t("行数","Rows")],[t("预计新增","New"),70,t("需审批","Approval"),10],[t("已存在","Existing"),5,t("重复","Duplicate"),5],[t("冲突","Conflict"),5,t("无效","Invalid"),5]],links:["approvals","recovery"], keywords:"表格 批量导入 录单 xlsx"});

  page("approvals", orders, "ListChecks", t("待办与审批中心", "Inbox & approvals"),
    t("先在「我的待办」分清待审批和待核实。需要做审批决定的单据才去审批中心。", "Distinguish approval requests from uncertain outcomes in the inbox. Use Approvals for actual decisions."),
    [
      [t("先看单号和金额", "Check the reference and amount"), t("同一账套和目标中，请为同一业务沿用原单号，保留前导零。达到 50,000 元（含）或更低的已配置门槛需要人工审批。仅预检不会生成待办。", "Keep the original business reference and leading zeros. Approval is required at 50,000 or your lower configured threshold. Preflight alone does not create an approval.")],
      [t("分清批准和执行", "Distinguish approval from execution"), t("冻结期间可能显示「已批准，待执行」。先回原批次核对冻结行，按证据处理后再继续。相同单号的内容变更会触发冲突，不要换号重投。", "Approved orders can wait while a batch is frozen. Check the original batch and reconcile the blocked row first. Do not resubmit changed data under a fresh number.")],
      [t("按原单号找任务", "Find the source record"), t("比对目标、客户、日期、金额和来源。批量订单要回原工作表核对源行和批次号。提示「先恢复」时，先在原环境恢复该批次。", "Compare target, customer, date, amount and source. Match the original sheet row and batch ID. If prompted, recover the batch in its original environment first.")],
      [t("逐笔复核", "Review one at a time"), t("仅有权限的复核人能做决定。仅限全新 qa-orders 100 行标准演示，核对后批准 000061 至 000066，驳回 000067 至 000070。", "Only an authorized reviewer can decide. For the fresh 100-row qa-orders exercise only, verify and approve 000061–000066 and reject 000067–000070.")],
      [t("回原批次刷新", "Refresh the original batch"), t("分开看审批决定、执行状态与目标回执。到「历史与审计」用运行编号核对证据。", "Review the decision, execution state and receipt separately. Use the run ID to check evidence in history and audit.")],
    ], t("批准代表已作决定。只有回执或完整台账与原单匹配，才能确认执行结果。", "Approval records a decision. Verify the outcome against a matching receipt or complete ledger."),
    t("身份、权限或金额不明时暂停。不要共享令牌或代他人批准。", "Stop if identity, permissions or amount are unclear. Never share tokens or approve on someone else’s behalf."),
    {links:["recovery","review"]});

  page("recovery", orders, "History", t("冻结、恢复与导出", "Recover & export"),
    t("断开或超时后，原单可能已经发出。保留原目录、批次号和回执。", "A disconnected transaction may already have been sent. Keep the original folder, batch ID and receipts."),
    [
      [t("回到原批次", "Return to the original batch"), t("从原安装目录重启对应入口，在「批量订单 → 最近批次」核对账套、版本和源行。只有确认队列中断时才点「恢复中断的队列」。", "Restart the original entry point. In recent batches check target, revision and source row. Recover an interrupted queue only after verifying the interruption.")],
      [t("逐行只读查账", "Reconcile each row read-only"), t("选中待核实行，点「只读查账」，比对单号、金额、回执和动作编号。标准演示的前三笔冻结查实后继续，最后两笔保留未决。", "Select an uncertain row and use the read-only lookup. Compare reference, amount, receipt and action ID. In the standard demo reconcile the first three freezes and leave the last two unresolved.")],
      [t("保留结果副本", "Keep a results copy"), t("只有获准管理员可验证身份、注明原因并放行无关订单。点「导出结果」，记下修订号，再下载工作簿，对照结果表与异常明细。", "Only an authorized admin may release unrelated orders after verification and a reason. Export results, note the revision and download the workbook to review results and exceptions.")],
    ], t("标准演示完成后应见 100 行、21 行异常、76 次创建请求、69 笔新增、79 条台账，含原有 10 条。另存副本不会重投。", "The standard exercise ends with 100 rows, 21 exceptions, 76 create requests, 69 additions and 79 ledger entries including 10 historical ones. Exports do not resend."),
    t("查不到记录不能证明没发送。证据不足时保留未决状态，不删库、不重置、不换号重试。", "No result does not prove an unsent request. Preserve unresolved records. Never delete, reset or renumber to retry."),
    {links:["orders","review"],keywords:"HOLD UNVERIFIED 超时 待核实 查账 断电 下载"});

  page("steps", plans, "ListOrdered", t("分步预检与子窗口", "Preflight multiple steps"),
    t("用发运单练习写两步清单，先登记承运商，再由子窗口带回资料。只检查计划，不执行。", "Plan two shipping steps to open carrier registration and return the details. Check the plan without running it."),
    [
      [t("准备发运单 A", "Prepare shipment A"), t("按「多窗口发运」一节打开全新窗口，不要手动填表。回操作台确认已绑定这个主窗，在「执行方式」选「仅预检」。", "Start a fresh shipment as in Shipping windows. Leave it blank. Check the workspace is bound to that parent window and select Preflight only.")],
      [t("打开分步执行", "Open step mode"), t("启用「分步执行」，把下面的示例复制到「步骤清单（JSON）」。每份清单可写 1 至 12 步，每步都要有目标动作 goal。", "Enable step mode and paste the example into Steps (JSON). A list accepts 1–12 steps. Each step needs a goal.")],
      [t("检查窗口与字段", "Check targets and values"), t("首步 target 用 current。后续用 child 进入子窗，用 parent 返回上级。换页时用 page 指定页名。对照 params 里的字段名和原值，运单号用文本保留前导零。", "Start with target current. Use child to enter a child window, parent to return and page to identify a tab. Review params and keep the waybill as text to preserve zeros.")],
      [t("点预检步骤", "Preflight the list"), t("查看步骤预览，确认动作顺序和窗口归属。按钮应为「预检步骤」。若显示「执行所列步骤」，先切回仅预检。", "Check the preview for order and window ownership. Look for Preflight steps. If the button reads Run listed steps, switch back to preflight first.")],
    ], t("只验证步骤格式和首窗，窗口应保持原样。示例没有保存步骤。预检通过无法证明后续转场可执行。", "Only the step syntax and first window are checked. This example omits saving. The window should be unchanged and later transitions remain unverified."),
    t("同名窗口、字段对不上或页签已经变化时停止并重新识别。不要用实际执行试错。", "Stop and rescan for duplicate windows, mismatched fields or changed tabs. Avoid live trial and error."),
    {example: JSON.stringify([
      {target:"current", goal:"登记承运商", params:Object.fromEntries(form)},
      {target:"child", goal:"应用承运商", params:Object.fromEntries(carrier)}
    ], null, 2), links:["shipping","desktop","flows"]});

  page("flows", plans, "Workflow", t("编排与发布流程", "Build a workflow"),
    t("用已登记的练习应用检查流程结构。普通用户可从「流程 → 已发布」查看可用版本。", "Inspect a workflow with a registered practice app. Published versions are available under Workflows."),
    [
      [t("登记发运父窗和子窗", "Register both shipping windows"), t("使用发运模板前，在高级窗口规则中同时匹配发运单和对应承运登记窗，限定具体轮次标签和 A/B。首次预览时只打开主窗。", "Before using the shipping template, match both the parent and carrier window in the advanced rule. Restrict it to one session tag and A/B. Start with only the parent open.")],
      [t("选择模板并绑定", "Choose and bind a template"), t("获准编辑时，从「设置 → 开发者与诊断」开启开发者视图并保存。进入「流程 → 流程编辑」，新建流程并选择对应的已登记应用。", "For authorized editing enable developer view in settings and save. Open the workflow editor, create a workflow and bind a registered app.")],
      [t("核对步骤", "Review steps"), t("Excel 订单检查查重、审批、创建、核验和输出的顺序。桌面发运要核对主窗、承运子窗、页签和字段。需要等待子窗时可设置 1 至 30 秒只读等待。", "For orders check duplicate detection, approval, creation, verification and output. For desktop shipping check the parent, child, tabs and fields. Add a 1–30 second read-only wait where needed.")],
      [t("通过检查再发布", "Validate before publishing"), t("点静态检查中的问题定位并修正，保存草稿后发布。要回看旧版，用「版本对比」恢复为新草稿。", "Select validation issues to locate and fix them. Save the draft before publishing. Compare versions to restore an earlier revision as a new draft.")],
      [t("打开已发布版本预览", "Preview the published version"), t("填合成数据，选「只读预览」。核对应用、单号、各步输入和失败处理。首窗预览不验证所有后续转场，确认执行才会改动目标。", "Enter synthetic values and choose a read-only preview. Check target, ID, inputs and failure handling. A preview checks the first window only. Confirmation can change the target.")],
    ], t("执行后按原单到目标台账核对保存次数与字段。窗口回执仍需独立验证，模拟付款交人工处理。", "Independently check the original ID, save count and fields. Window receipts still need verification. Leave payment exercises to a human."),
    t("缺少可绑定目标、版本已变化或出现部分执行时停止。从应用根目录运行 tests/manual/Start-D14-Practice.cmd 可体验订单流程。", "Stop for unavailable targets, changed versions or partial execution. Run tests/manual/Start-D14-Practice.cmd from the application root for order practice."),
    {command:".\\tests\\manual\\Start-D14-Practice.cmd",links:["record","transfer","review"]});

  const extra = t("从应用根目录打开专用练习脚本，按本轮终端显示的地址操作。", "Run the practice script from the application root and open the URL shown in its terminal.");
  page("record", plans, "Video", t("录制发运示范", "Record a shipment"),
    extra + t(" 发运录制使用 tests/manual/Start-D15-Practice.cmd，需要匹配的已审核 FormLab Pro。", " Use tests/manual/Start-D15-Practice.cmd with the reviewed FormLab Pro build."), [
      [t("分清两扇窗口", "Identify two windows"), t("只有配套环境就绪后，进入「流程编辑 → 操作录制」。核对 TEACH 和 REPLAY，后者应为空白。示范会实际改变 TEACH，期间不要保存。", "Only in a provisioned environment open the workflow recorder. Identify TEACH and the blank REPLAY. Demonstration changes TEACH. Never save during the demonstration.")],
      [t("逐步示范", "Demonstrate each action"), t("每次声明一步，切到 TEACH 按下方样例填前三项，点「登记承运商」后填另两项，最后点「应用承运商」。每做一步都回到工作台核对。", "Declare each action. In TEACH enter the first three sample values, select 登记承运商, fill the last two and select 应用承运商. Check each step in the console.")],
      [t("复核草稿", "Inspect the draft"), t("检查转场和字段用途，绑定空白 REPLAY 窗口。保存发布后换一组模拟数据，只读预览并核对目标。保存权限须单独确认。", "Check transitions and field purposes. Bind blank REPLAY. Save and publish, then preview with new synthetic data. Saving requires separate authorization.")],
    ], t("TEACH 保存次数应为零。核对复演时使用新值，运单号前导零完整。", "TEACH must have zero saves. Verify new values and leading zeros in replay."),
    t("窗口不符、漏步或超时就停。丢弃录制无法撤销已经输入的内容。", "Stop for missing steps, timeouts or unexpected windows. Discarding does not reverse edits."),
    {sample:[...form,...carrier],links:["shipping","flows"],keywords:"D15 TEACH REPLAY"});

  page("transfer", plans, "ArrowRightLeft", t("从 A 到 B 填报", "Transfer from A to B"),
    extra + t(" 运行 tests/manual/Start-D16-Practice.cmd。", " Run tests/manual/Start-D16-Practice.cmd."), [
      [t("确认来源和目标", "Confirm source and destination"), t("在专用练习环境中，把「发运登记回填」绑定到隔离目标 B，校验并发布。打开对应版本，选择桌面出库窗口 A 和「仅填一单」。", "In the dedicated lab bind and publish the shipping workflow for isolated B. Open that version and select desktop source A with single-entry fill only.")],
      [t("检查五列与用途", "Review five values"), t("只读预览时比对出库关联号、收件单位、目的地、物流公司和面单号。确认 A 为原单，B 为空白。Excel 来源用「发运」工作表，五列均设为文本。", "Preview the reference, recipient, destination, carrier and waybill. Verify A’s record and blank B. For Excel use sheet 发运 with all five columns as text.")],
      [t("核对后移交", "Verify the handoff"), t("只有获准演练才确认。仅填模式在人工接手处停止。经办人在 B 核对保存后，回到原批次只读核验。另开批量练习才使用「填写并提交」。", "Confirm only an authorized exercise. Fill only stops at handoff. After manual review and saving in B, verify read-only in the original batch. Reserve fill and submit for a separate batch exercise.")],
    ], t("来源 A 保持不变。按票号比对 B 台账的五项，分开统计新增、已存在和复用。", "Check that A is unchanged. Match the five fields by receipt in B and distinguish new, existing and reused entries."),
    t("来源切单、同名窗口、部分填入或核验不全时保留原批次，不清空重发。", "Stop on changed sources, duplicate titles, partial fills or missing evidence. Keep the batch and avoid resending."),
    {links:["flows","review"],keywords:"跨软件 D16 Shipments.xlsx"});

  page("nocode", plans, "Blocks", t("免代码接入与示范", "No-code studio"),
    t("免代码工作台使用独立测试副本。示范会改动副本，准备好可信、可丢弃的模拟软件后再开始。", "No-code training edits a separate test copy. Start only with trusted, disposable software and synthetic data."),
    [
      [t("选择测试副本", "Select a test copy"), t("将获准的测试副本放进 workbench\\NoCode-Inbox，运行 workbench\\Start-NoCode.bat。清单在启动时锁定，新增文件后要先结束本次会话再重开。", "Place the authorized test copy in workbench\\NoCode-Inbox and run workbench\\Start-NoCode.bat. Restart the session to detect newly added files.")],
      [t("逐步示范", "Teach one action at a time"), t("核对软件版本再点「启动并示范」。选择可用字段，逐项给出互不相同的模拟值，留一个文本字段作为唯一单号。每步回看当前界面。", "Verify the version before starting. Pick available fields, assign distinct example values and reserve a text field for the unique reference. Review after each step.")],
      [t("独立核账后发布", "Verify before publishing"), t("仅在确认编辑不会自动保存且只有一个保存按钮时，才授权示范保存。重开台账，对照每项输入及新增行，匹配单号和各列后校验发布。", "Authorize a demonstration save only with one known save action and no auto-save. Reopen the ledger, match the new row and all columns by reference, then validate and publish.")],
      [t("先预览并查重", "Preview duplicates first"), t("打开已发布流程，填一张模拟单或导入 Excel，逐列核对后点「预览并查重」。确认保存会实际写入独立副本，核验结果后可导出 CSV。", "Open the published workflow, fill a sample or import Excel and map columns. Preview duplicates. Confirming a save writes to the separate copy. Check results before exporting CSV.")],
    ], t("发布后还需在独立业务副本中核验模拟单，确认输入、回读和台账一致。", "After publication verify a sample in the separate business copy. Compare inputs, readback and ledger."),
    t("不要启动来源不明的程序。台账不完整、结果待查或单号冲突时停止，保留核账历史。", "Avoid untrusted programs. Stop for incomplete ledgers, uncertain results or reference conflicts. Preserve the history."),
    {links:["binding","review"]});

  page("settings", plans, "Settings", t("模型与常见问题", "Models & troubleshooting"),
    t("先确定问题出在本机环境、窗口识别还是模型连接。普通练习无需配置远端模型。", "Separate local setup, window detection and model connection issues. Basic practice needs no remote model."),
    [
      [t("找不到窗口", "Window missing"), t("检查桌面解锁、目标未最小化、两边权限相同。刷新本机窗口，按完整标题、进程和标签选窗。窗口重开或换页后重新识别。", "Unlock the desktop. Keep the target visible at the same privilege level. Refresh windows and check title, process and tag. Rescan after reopening or switching pages.")],
      [t("工作台打不开", "Console unavailable"), t("回启动中心核对实际地址，点「打开工作台」。首次安装失败查 workbench\\first-run.log。白屏时先确认没有未保存草稿，再刷新。", "Check the actual address in the launcher and reopen the workbench. Inspect workbench\\first-run.log for setup errors. Check for unsaved drafts before reloading.")],
      [t("需要远端模型", "Remote model required"), t("仅在获准环境进入「设置 → 模型配置」。BeeBridge.exe 图形入口使用 DeepSeek 预设，图文共用文本密钥。保存后测试视觉模型。需要时单独勾选「自动视觉识别已选桌面窗口」并保存。原生交互控件不超过 6 个时可发送无文字布局图，可能产生费用。", "Only when authorized, open model settings. The BeeBridge.exe launcher uses a DeepSeek preset and a shared text key. Save settings before testing text or vision. Remote tests need network access.")],
      [t("查看诊断", "Inspect diagnostics"), t("在「设置 → 开发者与诊断」查看脱敏诊断信息。导出前核对内容，避免分享业务资料。", "Inspect redacted diagnostics in developer settings. Review exports before sharing to protect business data.")],
    ], t("模型连通只说明测试请求成功。启用蜂群前另行核对允许发送的控件摘要或图像范围。", "A connection test checks a request only. Review permitted control summaries or images before enabling the agent team."),
    t("未授权外发数据时不要启用远端分析。不要把密钥写到教程搜索框、样例文件或截图中。", "Keep remote analysis off without authorization. Keep keys out of searches, examples and screenshots."),
    {links:["setup","desktop"],keywords:"LLM VLM API Key 网络 故障 密钥 DeepSeek AI"});
  return pages;
}
