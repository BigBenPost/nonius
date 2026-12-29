from __future__ import annotations

SUPPORTED_LANGUAGES: tuple[str, ...] = ("en", "zh_CN")

LANGUAGE_LABELS: dict[str, str] = {
    "en": "English",
    "zh_CN": "简体中文",
}

_CURRENT_LANGUAGE: str = "en"


def normalize_language(language: str | None) -> str:
    raw = (language or "").strip().lower().replace("-", "_")
    if raw in ("zh", "zh_cn", "zh_hans", "cn", "chinese"):
        return "zh_CN"
    return "en"


def get_language() -> str:
    return _CURRENT_LANGUAGE


def set_language(language: str | None) -> str:
    global _CURRENT_LANGUAGE
    _CURRENT_LANGUAGE = normalize_language(language)
    return _CURRENT_LANGUAGE


_DOMAIN_LABELS_ZH: dict[str, str] = {
    "overview": "总览",
    "cpu": "CPU",
    "gpu": "GPU",
    "storage": "存储",
    "fans": "风扇与散热",
    "memory": "内存与显存",
    "network": "网络",
    "power": "功耗与电量",
    "system": "系统与主板",
}

_DOMAIN_SUBTITLES_EN: dict[str, str] = {
    "overview": "Cross-hardware live & historical comparison · Select any subsystem on the left",
    "cpu": "Package, IA/GT cores, individual cores, power rails, and core voltages",
    "gpu": "GPU diode & hotspot thermals, board power, and core voltage",
    "storage": "NVMe / SSD thermal zones and drive sensors",
    "fans": "Active tachometer RPM curves, coolant flow, and PWM duty cycle",
    "memory": "System RAM utilization, footprint, and GPU VRAM allocation",
    "network": "Network interface throughput and transfer counters",
    "power": "Combined Total Power model, live component breakdown, sundial, and 30-day ledger",
    "system": "Motherboard, chipset, VRM, and auxiliary platform sensors",
}

_DOMAIN_SUBTITLES_ZH: dict[str, str] = {
    "overview": "跨硬件实时与历史对比 · 在左侧切换任意硬件子系统",
    "cpu": "封装温度、核心频率、使用率、功耗轨与核心电压",
    "gpu": "GPU 核心与热点温度、板卡功耗、使用率与核心电压",
    "storage": "NVMe / SSD 温度与磁盘读写状态",
    "fans": "风扇转速曲线、水冷流速与 PWM 占空比",
    "memory": "系统内存占用、已用容量与 GPU 显存分配",
    "network": "网络接口实时速率与累计流量",
    "power": "总功耗模型、分项实时功耗、24 小时用电日晷与 30 天账单",
    "system": "主板、芯片组、供电与辅助平台传感器",
}

_UNIT_TITLES_EN: dict[str, str] = {
    "°C": "Temperature",
    "W": "Power",
    "V": "Voltage",
    "RPM": "Fan Speed",
    "%": "Utilization / Duty",
    "MHz": "Clock Speed",
    "MB": "Memory / Data",
    "GB": "Capacity",
    "A": "Current",
    "L/h": "Flow Rate",
    "KB/s": "Network Rate",
    "MB/s": "Throughput",
    "Mbps": "Link Speed",
    "Hz": "Refresh Rate",
    "x": "Multiplier",
    "FPS": "Frame Rate",
}

_UNIT_TITLES_ZH: dict[str, str] = {
    "°C": "温度",
    "W": "功耗",
    "V": "电压",
    "RPM": "风扇转速",
    "%": "使用率 / 占比",
    "MHz": "频率",
    "MB": "内存 / 容量",
    "GB": "空间容量",
    "A": "电流",
    "L/h": "流速",
    "KB/s": "网络速率",
    "MB/s": "读写吞吐",
    "Mbps": "连接速率",
    "Hz": "刷新率",
    "x": "倍频",
    "FPS": "帧率",
}

_UI_GROUP_LABELS_ZH: dict[str, str] = {
    "thermals": "温度",
    "power": "功耗",
    "voltages": "电压",
    "fans": "风扇与占空比",
    "clocks": "频率与负载",
    "memory": "内存与显存",
    "system": "网络与系统",
}

_UI_GROUP_SHORT_ZH: dict[str, str] = {
    "thermals": "温度",
    "power": "功耗",
    "voltages": "电压",
    "fans": "风扇",
    "clocks": "频率",
    "memory": "内存",
    "system": "系统",
}

_TRANSLATIONS: dict[str, dict[str, str]] = {
    "en": {
        # App & MainWindow
        "window.title": "Nonius — Hardware & Power Diary",
        "window.title.demo": "Nonius — Hardware & Power Diary (Demo)",
        "nav.monitor": "Monitor",
        "nav.sensors": "Sensors",
        "nav.settings": "Settings",
        "theme.light": "   Light",
        "theme.dark": "   Dark",
        "theme.tip.to_light": "Switch to Inkhead (Light theme)",
        "theme.tip.to_dark": "Switch to Night Fog (Dark theme)",
        "status.connecting": "Connecting…",
        "status.demo": "Demo · {sec}s",
        "status.aida64": "AIDA64 · {sec}s",
        "status.aida64_waiting": "AIDA64 · Waiting",
        "status.disconnected": "Disconnected",
        "status.db_error": "Database error",
        "db.size": "DB {size}",
        "notice.settings": "Settings →",
        "notice.dismiss": "Dismiss",
        "notice.db_read_error": "Unable to read local database: {err}",
        "footer.workspace": "Master-Detail Workspace · Unified 15m–30d Timeline · Gaps excluded",
        "footer.updated": "Updated {time} · v{version}",
        "footer.waiting": "Waiting for snapshot · v{version}",
        # Tray & Dialogs
        "tray.open": "Open Nonius",
        "tray.refresh": "Refresh AIDA64 Now",
        "tray.flush": "Flush 1m Buckets",
        "tray.quit": "Quit & Stop Logging",
        "tray.tooltip.default": "Nonius · Hardware & Power Diary",
        "tray.tooltip.power_today": "Power: {watts:.1f} W · Today {kwh:.2f} kWh ({cost})",
        "tray.tooltip.today": "Today {kwh:.2f} kWh ({cost})",
        "tray.minimized.title": "Nonius is logging in the background",
        "tray.minimized.body": "Use the system tray menu to quit and stop logging.",
        "dialog.unsaved.title": "Unsaved changes",
        "dialog.unsaved.body": "Discard unsaved changes in {names} and quit Nonius?",
        "dialog.and": " and ",
        "dialog.legacy.imported": "Legacy Powerlog Imported",
        "dialog.legacy.title": "Legacy Import",
        "dialog.export.in_progress.title": "Export in progress",
        "dialog.export.in_progress.body": "Please wait for the current export to finish.",
        "dialog.export.title": "Export Nonius Data",
        "dialog.export.filter_json": "JSON files (*.json)",
        "dialog.export.filter_csv": "CSV files (*.csv)",
        "dialog.export.complete.title": "Export Complete",
        "dialog.export.complete.body": "Saved {count:,} records to:\n{path}",
        "dialog.export.failed.title": "Export Failed",
        # Monitor Page
        "mon.subsystems": "SUBSYSTEMS",
        "mon.overview": "Overview",
        "mon.total_power": "Total Power (Model)",
        "mon.export_csv": "Export CSV",
        "mon.export_json": "JSON",
        "mon.range.15m": "15m",
        "mon.range.1h": "1h",
        "mon.range.today": "Today",
        "mon.range.7d": "7d",
        "mon.range.30d": "30d",
        "mon.range.custom": "Custom",
        "mon.prev_day": "Previous day",
        "mon.next_day": "Next day",
        "mon.reset_zoom": "Reset Zoom",
        "mon.envelope": "Envelope",
        "mon.envelope.tip_live": "Min/max envelope applies to 1m and 15m rollups.",
        "mon.envelope.tip_rollup": "Toggle shaded min–max envelope band on rollup curves.",
        "mon.chart_note": (
            "Hover to sync crosshair · Drag or Ctrl+wheel to zoom · Double-click to reset · "
            "1m windows report 1m-bucket P95 · Dotted baseline marks unrecorded gaps"
        ),
        "mon.edit_rails": "Edit energy rails →",
        "mon.formula.label": "<b>Energy Formula:</b> {expr}{suffix}",
        "mon.formula.overhead": "Overhead",
        "mon.formula.empty": (
            "<b>Energy Formula:</b> No power rails selected — click Edit energy rails →"
        ),
        "mon.waiting_data": "Waiting for data",
        "mon.ov_sub": "CPU · GPU · Total power",
        "mon.tracked": "{n} tracked",
        "mon.rails_one": "1 rail",
        "mon.rails_many": "{n} rails",
        "mon.ledger_30d": "30d ledger",
        "mon.batt_short": "Batt {pct}%",
        "mon.cpu_sensors": "CPU sensors",
        "mon.gpu_sensors": "GPU sensors",
        "mon.system_ram": "System RAM",
        "mon.domain_title": "{label} · {count} sensor{plural}",
        "mon.today_energy": "Today's Energy",
        "mon.today_cost": "Today's Cost",
        "mon.more_chip": "+ More…",
        "mon.more_count": "+ {n} more",
        "mon.presets.label": "Quick presets:",
        "mon.presets.defaults": "Defaults",
        "mon.presets.all_cores": "All Cores",
        "mon.presets.all": "Select All",
        "mon.presets.clear": "Clear",
        "mon.res.none": "No sensors",
        "mon.res.live": "{sec}s live RAM",
        "mon.res.15m": "15m archive (Min/Avg/Max)",
        "mon.res.1m": "1m rollup (Min/Avg/1m-P95/Max)",
        "mon.chart.empty_select": "Select at least one sensor to plot curves.",
        "mon.chart.empty_live": "Waiting for {sec}s live samples…",
        "mon.chart.empty_history": "No recorded history in the selected time range.",
        "mon.card.compute": "Compute & Storage",
        "mon.card.cpu_link": "CPU →",
        "mon.card.power_rails": "Active Power Rails",
        "mon.card.breakdown_link": "Breakdown →",
        "mon.card.today_energy": "Today's Energy",
        "mon.card.ledger_link": "30d ledger →",
        "mon.not_exported": "Not exported",
        "mon.memory_row": "Memory",
        "mon.voltages_row": "Voltages",
        "mon.system_overhead": "System Overhead",
        "mon.no_recorded_intervals": "No recorded intervals",
        "mon.no_recorded_today": "No recorded intervals today",
        "mon.rec_avg": "Rec {dur} · Avg {watts:.1f} W",
        "mon.dial.hover_hint": "Hover dial spokes · 15m slots",
        "mon.dial.avg": "Avg {watts:.1f} W",
        "mon.dial.no_samples": "No samples",
        "mon.dial.slot_empty": "{start}–{end} · No recorded samples",
        "mon.dial.slot_val": "{start}–{end} · Avg {watts:.1f} W · {kwh:.3f} kWh ({cost})",
        "mon.sub.all_sensors": "All Sensors",
        "mon.sub.all_domain_sensors": "All {label} Sensors",
        "mon.sub.table_hint": "Check Plot to overlay · Click ★ to pin to Overview",
        "mon.sub.col.plot": "Plot",
        "mon.sub.col.pin": "Pin ★",
        "mon.sub.col.sensor": "Sensor",
        "mon.sub.col.cat_id": "Category · ID",
        "mon.sub.col.live": "Live",
        "mon.sub.col.min": "Min",
        "mon.sub.col.avg": "Avg",
        "mon.sub.col.p95": "P95",
        "mon.sub.col.max": "Max",
        "mon.sub.pin_tip": "Show on Overview quick chips and tray tooltip",
        "mon.sub.energy_tag": "[Energy]",
        "mon.power.sundial_title": "24h Power Sundial",
        "mon.power.recorded": "Recorded",
        "mon.power.avg_power": "Average Power",
        "mon.power.peak_power": "Peak Power",
        "mon.power.est_cost": "Est. Cost",
        "mon.power.daily_bars": "Daily Energy (kWh)",
        "mon.power.export_30d": "Export 30d CSV",
        "mon.power.bars_hint": "Click any bar or ledger row to inspect that day.",
        "mon.power.ledger_title": "30-Day Energy Ledger",
        "mon.power.tariff_prefix": "Tariff: {tariff}",
        "mon.power.col.date": "Date",
        "mon.power.col.energy": "Energy (kWh)",
        "mon.power.col.cost": "Est. Cost (¥)",
        "mon.power.col.recorded": "Recorded",
        "mon.power.col.peak_power": "Peak Power",
        "mon.power.col.peak_temp": "Peak Temp",
        "mon.bars.today": "Today",
        # Sidebar & Banner Onboarding
        "onboard.sidebar.open": "+ Enable Fans / Clocks in AIDA64 ▾",
        "onboard.sidebar.close": "+ Enable Fans / Clocks in AIDA64 ▴",
        "onboard.sidebar.dismiss_tip": "Dismiss AIDA64 setup hint",
        "onboard.step1": (
            "<b>1.</b> AIDA64 → File → Preferences → Hardware Monitoring → External Applications"
        ),
        "onboard.step2": "<b>2.</b> Keep <b>Enable shared memory</b> checked (read-only)",
        "onboard.step3": "<b>3.</b> Tick Fans, Clocks, Utilization, or Memory, then click Apply",
        "onboard.banner.show": "Enable in AIDA64 ▾",
        "onboard.banner.hide": "Hide ▴",
        "onboard.banner.dismiss": "Dismiss",
        "onboard.banner.summary": (
            "<b>{count} {noun} not exported by AIDA64:</b> {names} "
            '<span style="color:{muted};">(auto-collapsed)</span>'
        ),
        "onboard.banner.cat_one": "category",
        "onboard.banner.cat_many": "categories",
        # Sensors Page
        "sen.title": "Sensors",
        "sen.subtitle": (
            "{count} AIDA64 sensor{plural} · Double-click Display Name to set a custom alias"
        ),
        "sen.search_placeholder": "Search sensor name, subsystem, or ID…",
        "sen.refresh": "Refresh AIDA64 ↻",
        "sen.formula.label": "<b>Energy Formula:</b> {expr}",
        "sen.formula.empty": (
            "<b>Energy Formula:</b> No power sensors selected — check one or more Power "
            "rails below to track daily energy (kWh)."
        ),
        "sen.double_count": (
            "Double-counting warning: CPU Package already includes CPU IA/GT/Uncore "
            "sub-rails — uncheck the overlapping sub-rail(s) to keep kWh accurate."
        ),
        "sen.filter.all": "All ({n})",
        "sen.filter.archived": "Archived",
        "sen.shown": "{shown} of {total} shown",
        "sen.col.record": "Record",
        "sen.col.pin": "Pin ★",
        "sen.col.energy": "Energy",
        "sen.col.name": "Display Name / Alias",
        "sen.col.subsystem": "Subsystem",
        "sen.col.cat_id": "Category · ID",
        "sen.col.status": "Status",
        "sen.col.live": "Live",
        "sen.tip.record": "Record 1-minute and 15-minute rollups to SQLite",
        "sen.tip.pin": "Show on Overview quick chips and tray tooltip",
        "sen.tip.energy": "Include power sensor in daily energy (kWh) integration",
        "sen.tip.name": "Double-click to set a custom display alias (clear to restore default)",
        "sen.empty.filter": "No sensors match your current search or filter.",
        "sen.empty.none": (
            "No AIDA64 sensors detected yet. Start AIDA64 with Shared Memory enabled "
            "and click Refresh AIDA64."
        ),
        "sen.status.archived": "Archived",
        "sen.status.live": "Live",
        "sen.status.sleeping": "Sleeping",
        "sen.feedback.default": (
            "Avoid double-counting overlapping power sensors (e.g., CPU Package already includes "
            "CPU Cores). Double-click Display Name to set a custom alias."
        ),
        "sen.feedback.unsaved": "Unsaved sensor changes",
        "sen.feedback.saved": "Sensor preferences saved.",
        "sen.revert": "Revert",
        "sen.save": "Save Changes",
        "sen.save_error": "Unable to save sensor settings",
        # Settings Page
        "set.title": "Settings",
        "set.subtitle": "Sampling, energy model, appearance, and local data",
        "set.revert": "Revert",
        "set.save": "Save Settings",
        "set.unsaved": "Unsaved changes",
        "set.saved": "Saved",
        "set.save_error": "Unable to save settings",
        "set.sec1.title": "Sampling & Retention",
        "set.sec1.desc": (
            "High-resolution live samples automatically cover the last 1 hour in memory "
            "with zero disk writes, then persist cleanly into 1m and 15m SQLite rollups."
        ),
        "set.sec1.badge": "Persistence starts at 1m buckets",
        "set.poll.title": "Live Poll Interval",
        "set.poll.desc": "How often AIDA64 shared memory is read",
        "set.poll.opt": "{sec} second{plural}{suffix}",
        "set.opt.default": " (default)",
        "set.ret.title": "1-Minute Rollup Retention",
        "set.ret.desc": "15-minute rollups are kept permanently",
        "set.ret.opt": "{days} days{suffix}",
        "set.temp.title": "AIDA64 Source Temp Unit",
        "set.temp.desc": "Must match AIDA64 hardware monitoring preferences",
        "set.temp.c": "°C (Celsius, AIDA64 default)",
        "set.temp.f": "°F (Fahrenheit, converted to °C)",
        "set.sec2.title": "Electricity Cost & Energy Model",
        "set.sec2.note": (
            "Active model: {rails} + {overhead:.1f} W overhead. "
            "Changing tariff recalculates displayed and exported costs (¥) without altering "
            "recorded kWh. Changing overhead resets the current energy integration chain."
        ),
        "set.sec2.rails_some": "{n} energy rail{plural}",
        "set.sec2.rails_none": "no energy rails selected",
        "set.tariff.title": "Tariff",
        "set.tariff.desc": "RMB per kWh",
        "set.overhead.title": "System Overhead",
        "set.overhead.desc": "Changing overhead resets the current energy integration chain",
        "set.sec3.title": "Appearance & Local Data",
        "set.lang.title": "Language",
        "set.lang.desc": "Switch interface language instantly (English / 简体中文)",
        "set.dark.title": "Dark theme (Night Fog)",
        "set.dark.desc": "Switch instantly between Inkhead light and Night Fog dark",
        "set.dark.tip": "Switch between Inkhead (light) and Night Fog (dark)",
        "set.tray.title": "Minimize to system tray on close",
        "set.tray.desc": "Keep logging quietly in the background",
        "set.db.title": "Database",
        "set.db.open": "Open Folder →",
        "set.db.demo_path": "Demo session (temporary database) · {size}",
        "set.import_legacy": "Import Legacy Data",
        "set.mig.completed": (
            "Legacy migration: Imported {samples:,} samples & {intervals:,} intervals "
            "from Powerlog (original Powerlog folder untouched)."
        ),
        "set.mig.msg": "Legacy migration: {message}",
        "set.mig.default": (
            "Legacy migration: One-time import from %LOCALAPPDATA%\\Powerlog runs "
            "automatically when starting a fresh default database."
        ),
        "set.about": (
            "Nonius v{version} · Have a problem? Contact "
            '<a href="mailto:{email}" style="color:{accent};">{email}</a>'
        ),
    },
    "zh_CN": {
        # App & MainWindow
        "window.title": "Nonius — 硬件监控与用电日记",
        "window.title.demo": "Nonius — 硬件监控与用电日记（演示）",
        "nav.monitor": "监控",
        "nav.sensors": "传感器",
        "nav.settings": "设置",
        "theme.light": "   浅色",
        "theme.dark": "   深色",
        "theme.tip.to_light": "切换到墨韵浅色主题（Inkhead）",
        "theme.tip.to_dark": "切换到夜雾深色主题（Night Fog）",
        "status.connecting": "正在连接…",
        "status.demo": "演示 · {sec}s",
        "status.aida64": "AIDA64 · {sec}s",
        "status.aida64_waiting": "AIDA64 · 等待中",
        "status.disconnected": "未连接",
        "status.db_error": "数据库错误",
        "db.size": "数据库 {size}",
        "notice.settings": "前往设置 →",
        "notice.dismiss": "关闭",
        "notice.db_read_error": "无法读取本地数据库：{err}",
        "footer.workspace": "主从监控台 · 15分–30天统一时间轴 · 自动排除休眠空档",
        "footer.updated": "更新于 {time} · v{version}",
        "footer.waiting": "等待首帧快照 · v{version}",
        # Tray & Dialogs
        "tray.open": "打开 Nonius",
        "tray.refresh": "立即刷新 AIDA64",
        "tray.flush": "立即写入 1 分钟汇总",
        "tray.quit": "退出并停止记录",
        "tray.tooltip.default": "Nonius · 硬件监控与用电日记",
        "tray.tooltip.power_today": "功耗：{watts:.1f} W · 今日 {kwh:.2f} kWh（{cost}）",
        "tray.tooltip.today": "今日 {kwh:.2f} kWh（{cost}）",
        "tray.minimized.title": "Nonius 正在后台持续记录",
        "tray.minimized.body": "可通过系统托盘菜单退出并停止记录。",
        "dialog.unsaved.title": "有未保存的更改",
        "dialog.unsaved.body": "是否放弃「{names}」中的未保存更改并退出 Nonius？",
        "dialog.and": "与",
        "dialog.legacy.imported": "旧版 Powerlog 数据已导入",
        "dialog.legacy.title": "导入旧版数据",
        "dialog.export.in_progress.title": "正在导出",
        "dialog.export.in_progress.body": "请等待当前导出任务完成。",
        "dialog.export.title": "导出 Nonius 数据",
        "dialog.export.filter_json": "JSON 文件 (*.json)",
        "dialog.export.filter_csv": "CSV 文件 (*.csv)",
        "dialog.export.complete.title": "导出完成",
        "dialog.export.complete.body": "已保存 {count:,} 条记录到：\n{path}",
        "dialog.export.failed.title": "导出失败",
        # Monitor Page
        "mon.subsystems": "硬件子系统",
        "mon.overview": "总览",
        "mon.total_power": "总功耗（模型）",
        "mon.export_csv": "导出 CSV",
        "mon.export_json": "JSON",
        "mon.range.15m": "15分",
        "mon.range.1h": "1小时",
        "mon.range.today": "今日",
        "mon.range.7d": "7天",
        "mon.range.30d": "30天",
        "mon.range.custom": "自定义",
        "mon.prev_day": "前一天",
        "mon.next_day": "后一天",
        "mon.reset_zoom": "重置缩放",
        "mon.envelope": "包络区间",
        "mon.envelope.tip_live": "最小–最大包络带适用于 1 分钟和 15 分钟汇总曲线。",
        "mon.envelope.tip_rollup": "切换汇总曲线上的最小–最大阴影包络带。",
        "mon.chart_note": (
            "悬停同步十字准线 · 拖动或 Ctrl+滚轮缩放 · 双击重置 · "
            "1分钟视图显示分桶 P95 · 虚线表示未记录空档"
        ),
        "mon.edit_rails": "编辑计费功耗轨 →",
        "mon.formula.label": "<b>电费功耗公式：</b>{expr}{suffix}",
        "mon.formula.overhead": "固定开销",
        "mon.formula.empty": "<b>电费功耗公式：</b>尚未选择功耗传感器 — 点击右侧编辑计费功耗轨 →",
        "mon.waiting_data": "等待数据",
        "mon.ov_sub": "CPU · GPU · 总功耗",
        "mon.tracked": "已跟踪 {n} 项",
        "mon.rails_one": "1 条功耗轨",
        "mon.rails_many": "{n} 条功耗轨",
        "mon.ledger_30d": "30天账单",
        "mon.batt_short": "电池 {pct}%",
        "mon.cpu_sensors": "CPU 传感器",
        "mon.gpu_sensors": "GPU 传感器",
        "mon.system_ram": "系统内存",
        "mon.domain_title": "{label} · {count} 项传感器",
        "mon.today_energy": "今日用电",
        "mon.today_cost": "今日电费",
        "mon.more_chip": "+ 更多…",
        "mon.more_count": "+ 其余 {n} 项",
        "mon.presets.label": "快速预设：",
        "mon.presets.defaults": "默认",
        "mon.presets.all_cores": "全部核心",
        "mon.presets.all": "全选",
        "mon.presets.clear": "清空",
        "mon.res.none": "未选传感器",
        "mon.res.live": "{sec}s 内存实时",
        "mon.res.15m": "15分钟归档（最小/平均/最大）",
        "mon.res.1m": "1分钟汇总（最小/平均/1分P95/最大）",
        "mon.chart.empty_select": "请至少勾选一个传感器以绘制曲线。",
        "mon.chart.empty_live": "等待 {sec}s 实时采样…",
        "mon.chart.empty_history": "所选时间范围内暂无历史记录。",
        "mon.card.compute": "计算与存储",
        "mon.card.cpu_link": "CPU →",
        "mon.card.power_rails": "当前计费功耗轨",
        "mon.card.breakdown_link": "明细 →",
        "mon.card.today_energy": "今日用电",
        "mon.card.ledger_link": "30天账单 →",
        "mon.not_exported": "未导出",
        "mon.memory_row": "内存",
        "mon.voltages_row": "电压",
        "mon.system_overhead": "系统固定开销",
        "mon.no_recorded_intervals": "暂无记录时段",
        "mon.no_recorded_today": "今日暂无记录时段",
        "mon.rec_avg": "已记 {dur} · 均耗 {watts:.1f} W",
        "mon.dial.hover_hint": "悬停表盘刻度 · 15分钟槽位",
        "mon.dial.avg": "均耗 {watts:.1f} W",
        "mon.dial.no_samples": "无采样",
        "mon.dial.slot_empty": "{start}–{end} · 无采样记录",
        "mon.dial.slot_val": "{start}–{end} · 均耗 {watts:.1f} W · {kwh:.3f} kWh（{cost}）",
        "mon.sub.all_sensors": "全部传感器",
        "mon.sub.all_domain_sensors": "全部 {label} 传感器",
        "mon.sub.table_hint": "勾选“绘图”叠加曲线 · 点击 ★ 置顶到总览",
        "mon.sub.col.plot": "绘图",
        "mon.sub.col.pin": "置顶 ★",
        "mon.sub.col.sensor": "传感器",
        "mon.sub.col.cat_id": "类别 · ID",
        "mon.sub.col.live": "实时",
        "mon.sub.col.min": "最低",
        "mon.sub.col.avg": "平均",
        "mon.sub.col.p95": "P95",
        "mon.sub.col.max": "最高",
        "mon.sub.pin_tip": "在总览快捷标签和托盘提示中优先展示",
        "mon.sub.energy_tag": "[计电]",
        "mon.power.sundial_title": "24小时用电日晷",
        "mon.power.recorded": "已记录时长",
        "mon.power.avg_power": "平均功耗",
        "mon.power.peak_power": "峰值功耗",
        "mon.power.est_cost": "估算电费",
        "mon.power.daily_bars": "每日用电（kWh）",
        "mon.power.export_30d": "导出 30 天 CSV",
        "mon.power.bars_hint": "点击任意柱状图或下方账单行即可查看当日详情。",
        "mon.power.ledger_title": "30天用电账单",
        "mon.power.tariff_prefix": "当前电价：{tariff}",
        "mon.power.col.date": "日期",
        "mon.power.col.energy": "电量 (kWh)",
        "mon.power.col.cost": "估算电费 (¥)",
        "mon.power.col.recorded": "已记录",
        "mon.power.col.peak_power": "峰值功耗",
        "mon.power.col.peak_temp": "最高温度",
        "mon.bars.today": "今日",
        # Sidebar & Banner Onboarding
        "onboard.sidebar.open": "+ 在 AIDA64 中启用风扇 / 频率 ▾",
        "onboard.sidebar.close": "+ 在 AIDA64 中启用风扇 / 频率 ▴",
        "onboard.sidebar.dismiss_tip": "关闭 AIDA64 配置提示",
        "onboard.step1": "<b>1.</b> AIDA64 → 文件 → 设置 → 硬件监控 → 外部程序",
        "onboard.step2": "<b>2.</b> 保持勾选 <b>启用共享内存</b>（Nonius 严格只读）",
        "onboard.step3": "<b>3.</b> 勾选风扇、频率、使用率或内存后点击应用",
        "onboard.banner.show": "在 AIDA64 中启用 ▾",
        "onboard.banner.hide": "收起 ▴",
        "onboard.banner.dismiss": "关闭",
        "onboard.banner.summary": (
            "<b>AIDA64 尚未导出 {count} 个类别：</b>{names} "
            '<span style="color:{muted};">（已自动折叠）</span>'
        ),
        "onboard.banner.cat_one": "类别",
        "onboard.banner.cat_many": "类别",
        # Sensors Page
        "sen.title": "传感器",
        "sen.subtitle": "共 {count} 项 AIDA64 传感器 · 双击「显示名称」可自定义别名",
        "sen.search_placeholder": "搜索传感器名称、子系统或 ID…",
        "sen.refresh": "刷新 AIDA64 ↻",
        "sen.formula.label": "<b>电费功耗公式：</b>{expr}",
        "sen.formula.empty": (
            "<b>电费功耗公式：</b>未选择功耗传感器 — "
            "在下方勾选一项或多项功耗轨以统计每日电量（kWh）。"
        ),
        "sen.double_count": (
            "重复计算警告：CPU Package 已包含 CPU IA/GT/Uncore 子轨 — "
            "请取消勾选重叠子轨以保证电量准确。"
        ),
        "sen.filter.all": "全部 ({n})",
        "sen.filter.archived": "已归档",
        "sen.shown": "已显示 {shown} / {total} 项",
        "sen.col.record": "记录",
        "sen.col.pin": "置顶 ★",
        "sen.col.energy": "计电",
        "sen.col.name": "显示名称 / 别名",
        "sen.col.subsystem": "所属子系统",
        "sen.col.cat_id": "类别 · ID",
        "sen.col.status": "状态",
        "sen.col.live": "实时",
        "sen.tip.record": "将 1 分钟和 15 分钟汇总记录到 SQLite",
        "sen.tip.pin": "在总览快捷标签和托盘提示中优先展示",
        "sen.tip.energy": "将该功耗传感器计入每日用电量（kWh）积分",
        "sen.tip.name": "双击设置自定义别名（清空可恢复默认名称）",
        "sen.empty.filter": "当前搜索或筛选条件下没有匹配的传感器。",
        "sen.empty.none": "暂未检测到 AIDA64 传感器。请启动 AIDA64 并启用共享内存，然后点击刷新。",
        "sen.status.archived": "已归档",
        "sen.status.live": "实时",
        "sen.status.sleeping": "休眠",
        "sen.feedback.default": (
            "请避免重复勾选重叠功耗轨（如 CPU Package 已包含各核心功耗）。"
            "双击显示名称可自定义别名。"
        ),
        "sen.feedback.unsaved": "有未保存的传感器更改",
        "sen.feedback.saved": "传感器设置已保存。",
        "sen.revert": "还原",
        "sen.save": "保存更改",
        "sen.save_error": "无法保存传感器设置",
        # Settings Page
        "set.title": "设置",
        "set.subtitle": "采样、电费模型、外观与本地数据",
        "set.revert": "还原",
        "set.save": "保存设置",
        "set.unsaved": "有未保存的更改",
        "set.saved": "已保存",
        "set.save_error": "无法保存设置",
        "set.sec1.title": "采样与保留",
        "set.sec1.desc": (
            "高频实时采样自动保留在内存中覆盖最近 1 小时（零磁盘写入），"
            "并按 1 分钟和永久 15 分钟汇总写入本地 SQLite。"
        ),
        "set.sec1.badge": "从 1 分钟汇总起写入磁盘",
        "set.poll.title": "实时轮询间隔",
        "set.poll.desc": "读取 AIDA64 共享内存的频率",
        "set.poll.opt": "{sec} 秒{suffix}",
        "set.opt.default": "（默认）",
        "set.ret.title": "1 分钟汇总保留时长",
        "set.ret.desc": "15 分钟汇总将永久保留",
        "set.ret.opt": "{days} 天{suffix}",
        "set.temp.title": "AIDA64 源温度单位",
        "set.temp.desc": "须与 AIDA64 硬件监控设置中的温度单位一致",
        "set.temp.c": "°C（摄氏度，AIDA64 默认）",
        "set.temp.f": "°F（华氏度，自动换算为 °C）",
        "set.sec2.title": "电费与功耗模型",
        "set.sec2.note": (
            "当前模型：{rails} + {overhead:.1f} W 固定开销。"
            "修改电价会实时重算展示与导出的电费（¥），不改动历史 kWh；"
            "修改固定开销会重置当前积分链。"
        ),
        "set.sec2.rails_some": "{n} 条计费功耗轨",
        "set.sec2.rails_none": "未选择计费功耗轨",
        "set.tariff.title": "电价",
        "set.tariff.desc": "元 / 千瓦时（RMB / kWh）",
        "set.overhead.title": "系统固定开销",
        "set.overhead.desc": "修改固定开销会重置当前的电量积分链",
        "set.sec3.title": "外观与本地数据",
        "set.lang.title": "语言",
        "set.lang.desc": "即时切换界面语言（English / 简体中文）",
        "set.dark.title": "深色主题（夜雾）",
        "set.dark.desc": "在墨韵浅色与夜雾深色主题间即时切换",
        "set.dark.tip": "在墨韵浅色（Inkhead）与夜雾深色（Night Fog）主题间切换",
        "set.tray.title": "关闭窗口时最小化到系统托盘",
        "set.tray.desc": "在后台静默持续记录",
        "set.db.title": "数据库",
        "set.db.open": "打开目录 →",
        "set.db.demo_path": "演示会话（临时数据库）· {size}",
        "set.import_legacy": "导入旧版数据",
        "set.mig.completed": (
            "旧版迁移：已从 Powerlog 导入 {samples:,} 条采样与 {intervals:,} 段用电记录"
            "（原 Powerlog 目录未做任何修改）。"
        ),
        "set.mig.msg": "旧版迁移：{message}",
        "set.mig.default": (
            "旧版迁移：全新默认数据库首次启动时会自动一次性从 "
            "%LOCALAPPDATA%\\Powerlog 导入历史数据。"
        ),
        "set.about": (
            "Nonius v{version} · 遇到问题？联系 "
            '<a href="mailto:{email}" style="color:{accent};">{email}</a>'
        ),
    },
}


def tr(key: str, *, lang: str | None = None, **kwargs) -> str:
    active = normalize_language(lang) if lang is not None else _CURRENT_LANGUAGE
    table = _TRANSLATIONS.get(active, _TRANSLATIONS["en"])
    template = table.get(key)
    if template is None:
        template = _TRANSLATIONS["en"].get(key, key)
    return template.format(**kwargs) if kwargs else template


def domain_label(domain: str, fallback: str = "", *, lang: str | None = None) -> str:
    active = normalize_language(lang) if lang is not None else _CURRENT_LANGUAGE
    if active == "zh_CN":
        return _DOMAIN_LABELS_ZH.get(domain, fallback or domain.title())
    if domain == "overview":
        return "Overview"
    return fallback or domain.title()


def domain_subtitle(domain: str, *, lang: str | None = None) -> str:
    active = normalize_language(lang) if lang is not None else _CURRENT_LANGUAGE
    table = _DOMAIN_SUBTITLES_ZH if active == "zh_CN" else _DOMAIN_SUBTITLES_EN
    return table.get(domain, "")


def unit_title(unit: str, *, lang: str | None = None) -> str:
    active = normalize_language(lang) if lang is not None else _CURRENT_LANGUAGE
    table = _UNIT_TITLES_ZH if active == "zh_CN" else _UNIT_TITLES_EN
    default = "传感器" if active == "zh_CN" else "Sensors"
    return table.get(unit, unit or default)


def ui_group_label(
    group: str, fallback: str = "", *, short: bool = False, lang: str | None = None
) -> str:
    active = normalize_language(lang) if lang is not None else _CURRENT_LANGUAGE
    if active == "zh_CN":
        table = _UI_GROUP_SHORT_ZH if short else _UI_GROUP_LABELS_ZH
        return table.get(group, fallback or group.title())
    return fallback or group.title()
