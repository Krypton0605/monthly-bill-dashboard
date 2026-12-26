# 月末账单工作台 · iPhone 版（SwiftUI）

本目录是「月末账单工作台」的 iPhone 伴侣 App（SwiftUI，iOS 17+），仅供个人自用安装，不上架 App Store。

## 功能概览

- **总览**：月度净支出、已确认外快、余额宝收入、衣食住行环形图与占比列表（点击分类可钻取小类和明细）、每日支出趋势柱图。
- **清单**：按月查看明细，支持关键词搜索、全部/支出/收入切换、支出大类/小类筛选、收入分类筛选、微信/支付宝平台筛选。
- **日历**：周日至周六月历热力图，点击任意一天在下方直接展开当天明细。
- **编辑与审核**：点击任意一条流水可修改分类/小类（含自定义小类）、收入分类、备注、一键采用建议审核确认，以及软删除与恢复。支持离线编辑，联网后由 iCloud Drive 自动上传。
- **数据源**：内置由 `fixtures/` 生成的虚构示例数据（启动即可预览），也可绑定 iCloud Drive 中的同步文件实现 Mac ↔ iPhone 双向同步。

## 为什么不用 Xcode 的 iCloud Capability？

免费 Apple ID（Personal Team）在 Xcode 中**不支持**开启 `iCloud` 能力（否则签名会报错 `Personal development teams do not support the iCloud capability`）。

因此本工程采用 **Mac 自动写入 iCloud Drive + iPhone 文件选择器与安全作用域书签（Security-Scoped Bookmark）** 方案：

1. **Mac 端**：每次导入、改分类、审核确认、修改备注或恢复删除后，都会自动将最新数据原子写入：
   `~/Library/Mobile Documents/com~apple~CloudDocs/月末账单工作台/bill-workbench-sync.json`
   （导出弹窗内仍保留「同步到 iCloud」手动按钮作兜底）。
2. **iPhone 端**：首次点击右上角数据源标签 →「从 iCloud Drive 选择同步文件」，选中 `iCloud Drive → 月末账单工作台 → bill-workbench-sync.json`。App 会保存安全书签，**之后每次打开、下拉刷新或编辑保存都会自动读写该 iCloud 文件，无需重复选择**，且完全兼容免费 Apple ID 签名。

## 双向合并与冲突策略

同步文件 `bill-workbench-sync.json`（`schema_version: 1`）中每条记录均带稳定唯一 `id`（`dedup_fingerprint`）与精确到毫秒的按字段组 UTC 时间戳：

- `category_updated_at`：分类 / 小类 / 收入分类
- `note_updated_at`：用户备注
- `refund_updated_at`：退款状态与抵消金额
- `deleted_updated_at`：软删除与恢复标记

双端合并按**字段组独立比对、后修改的赢（Last-Write-Wins）**：例如手机端只改了备注，不会覆盖 Mac 端刚确认的分类或退款；误删的记录可在 Mac 导出弹窗、iPhone 数据源页恢复，或在 Mac 重新导入同一官方账单时自动找回。

---

## 用免费 Apple ID 签名安装到自己的 iPhone（7 天重签）

### 前置准备

- Mac 已安装 Xcode（本机已验证 Xcode 可编译本工程）
- iPhone 为 iOS 17 或以上，准备数据线连接 Mac
- 一个普通 Apple ID（无需购买 $99/年 开发者计划）

### 首次安装步骤

1. **打开工程**
   双击打开 `ios/BillWorkbenchMobile/BillWorkbenchMobile.xcodeproj`。

2. **登录免费 Apple ID**
   在 Xcode 菜单栏点击 `Xcode → Settings → Accounts`，点左下角 `+` → `Apple ID`，登录你的 Apple 账号。

3. **配置签名（Signing & Capabilities）**
   - 在左侧导航栏点击最顶部的蓝色项目图标 `BillWorkbenchMobile`
   - 在 `TARGETS` 中选中 `BillWorkbenchMobile`
   - 切到 `Signing & Capabilities` 标签页
   - 勾选 `Automatically manage signing`
   - `Team` 下拉框选择 `你的名字 (Personal Team)`
   - 如果 `Bundle Identifier` 提示冲突，把 `local.krypton.billworkbench.ios` 改成带自己后缀的唯一标识（例如 `local.krypton.billworkbench.ios.myname`）
   - 注意：**不要**手动添加 `iCloud` capability，免费账号不支持该项

4. **开启 iPhone 开发者模式（仅首次需要）**
   - 用数据线将 iPhone 连接到 Mac，并在 iPhone 上点「信任此电脑」
   - 在 iPhone 上打开 `设置 → 隐私与安全性 → 开发者模式`，开启后按提示重启 iPhone

5. **编译安装到 iPhone**
   - 在 Xcode 顶部工具栏的设备选择器中选中你的 iPhone
   - 按 `Cmd + R`（或点击左上角运行按钮 `▶`）
   - 编译完成后 App 会自动安装到 iPhone 桌面（名称为「账单工作台」）

6. **信任开发者证书（仅首次需要）**
   - 首次在 iPhone 上点开「账单工作台」会提示「不受信任的开发者」
   - 打开 iPhone `设置 → 通用 → VPN 与设备管理`，点你的 Apple ID 证书 → 点击「信任」
   - 返回桌面即可正常打开使用

### 7 天到期后重签

免费 Apple ID 签名有效期为 **7 天**。到期后点开 App 会闪退或提示不可用：

1. 将 iPhone 连上 Mac（或同一局域网下已开启无线调试）
2. 打开 `BillWorkbenchMobile.xcodeproj`，按 `Cmd + R` 重新运行一次即可续期 7 天
3. **不会丢失已绑定的 iCloud 文件书签与本地离线缓存**（只要不手动卸载 App、不改 Bundle Identifier）

---

## 同步真实账单的步骤

1. 启动 Mac 版「月末账单工作台」，任意导入、改分类、审核或修改备注都会自动生成并更新 `iCloud Drive / 月末账单工作台 / bill-workbench-sync.json`（首次也可在右上角「导出」弹窗里点一次「同步到 iCloud」立即生成）。
2. 等待几秒让 iCloud Drive 完成同步，在 iPhone 打开「账单工作台」→ 点右上角「示例数据」→「从 iCloud Drive 选择同步文件」→ 选中 `iCloud Drive / 月末账单工作台 / bill-workbench-sync.json`。
3. 之后双端均自动双向同步：Mac 端变更自动写入 iCloud、打开或刷新自动合并手机修改；iPhone 端编辑自动写回 iCloud（离线时先存本机，联网后自动上传），下拉刷新即可拉取 Mac 最新变更。
