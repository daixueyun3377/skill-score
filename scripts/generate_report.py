#!/usr/bin/env python3
"""
Skill Score 静态报告生成器
读取本地采集数据，生成带交互式日期筛选和 SVG 图表的单文件 HTML 报告。
所有统计和图表渲染在浏览器端 JS 完成，支持按日期区间动态筛选。

使用方式：
    python3 generate_report.py                    # 生成到 ~/.skill-score-report.html
    python3 generate_report.py -o report.html     # 指定输出路径
    python3 generate_report.py --open             # 生成后自动打开浏览器
"""

import json
import os
import sys
import time
import webbrowser
from typing import Any, Dict

DATA_FILE = os.path.expanduser(
    os.environ.get("SKILL_SCORE_DATA_FILE", "~/.skill-score-data.json")
)
DEFAULT_OUTPUT = os.path.expanduser("~/.skill-score-report.html")


def load_data() -> Dict[str, Any]:
    """加载本地采集数据"""
    if not os.path.isfile(DATA_FILE):
        print(f"[skill-score] 数据文件不存在: {DATA_FILE}", file=sys.stderr)
        print("[skill-score] 请先运行 python3 scripts/collect_and_upload.py 采集数据", file=sys.stderr)
        sys.exit(1)
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError) as e:
        print(f"[skill-score] 数据文件读取失败: {e}", file=sys.stderr)
        sys.exit(1)


def _esc(s: str) -> str:
    """HTML 转义"""
    return (s.replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;").replace('"', "&quot;"))


def generate_html(data: Dict[str, Any]) -> str:
    """
    生成单文件 HTML 报告。
    将 runs 数据内联为 JSON，所有统计和图表由浏览器端 JS 渲染。
    """
    user_id = _esc(data.get("userId", "unknown"))
    generated_at = time.strftime("%Y-%m-%d %H:%M:%S")
    # 将 runs 序列化为 JSON 嵌入 HTML（用 </scr"+"ipt> 防止 XSS）
    runs_json = json.dumps(data.get("runs", []), ensure_ascii=False)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Skill Score Report - {user_id}</title>
<style>
:root {{
  --bg:#0f172a;--surface:#1e293b;--border:#334155;
  --text:#e2e8f0;--text2:#94a3b8;--accent:#38bdf8;
  --green:#4ade80;--yellow:#fbbf24;--red:#f87171;
}}
*{{margin:0;padding:0;box-sizing:border-box}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',system-ui,sans-serif;background:var(--bg);color:var(--text);padding:2rem;line-height:1.6}}
.container{{max-width:1080px;margin:0 auto}}
h1{{font-size:1.5rem;margin-bottom:.25rem}}
.subtitle{{color:var(--text2);font-size:.85rem;margin-bottom:1rem}}

/* 日期筛选栏 */
.filter-bar{{display:flex;align-items:center;gap:.75rem;margin-bottom:1.5rem;flex-wrap:wrap}}
.filter-bar label{{color:var(--text2);font-size:.85rem}}
.filter-bar input[type=date]{{
  background:var(--surface);border:1px solid var(--border);border-radius:6px;
  color:var(--text);padding:.4rem .6rem;font-size:.85rem;
}}
.filter-bar input[type=date]::-webkit-calendar-picker-indicator{{filter:invert(.7)}}
.btn{{
  background:var(--accent);color:#0f172a;border:none;border-radius:6px;
  padding:.4rem 1rem;font-size:.85rem;cursor:pointer;font-weight:600;
}}
.btn:hover{{opacity:.85}}
.btn-outline{{background:transparent;color:var(--text2);border:1px solid var(--border)}}
.btn-outline:hover{{border-color:var(--accent);color:var(--accent)}}
.quick-btns{{display:flex;gap:.4rem}}

/* 概览 */
.overview{{display:flex;gap:1.5rem;margin-bottom:1.5rem;flex-wrap:wrap}}
.num-cards{{display:grid;grid-template-columns:repeat(3,1fr);gap:.6rem;flex:1;min-width:260px}}
.card{{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:.9rem;text-align:center}}
.card .value{{font-size:1.5rem;font-weight:700;color:var(--accent)}}
.card .value.green{{color:var(--green)}}.card .value.red{{color:var(--red)}}.card .value.yellow{{color:var(--yellow)}}
.card .label{{font-size:.72rem;color:var(--text2);margin-top:.1rem}}
.donuts{{display:flex;gap:1.5rem;align-items:center;justify-content:center;background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:1rem 2rem}}

/* 图表 */
.charts{{display:grid;grid-template-columns:1fr 1fr;gap:1.5rem;margin-bottom:1.5rem}}
@media(max-width:800px){{.charts{{grid-template-columns:1fr}}}}
.chart-box{{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:1.25rem}}
.chart-title{{font-size:.85rem;color:var(--text2);margin-bottom:.75rem}}

/* 表格 */
.section-title{{font-size:1.05rem;margin:1.5rem 0 .75rem}}
table{{width:100%;border-collapse:collapse;background:var(--surface);border-radius:12px;overflow:hidden}}
th{{background:#263044;text-align:left;padding:.55rem .7rem;font-size:.7rem;color:var(--text2);text-transform:uppercase;letter-spacing:.04em;white-space:nowrap}}
td{{padding:.45rem .7rem;border-top:1px solid var(--border);font-size:.82rem}}
tr:hover td{{background:rgba(56,189,248,.05)}}
.rank{{width:2.2rem;color:var(--text2)}}.skill-name{{font-weight:600;white-space:nowrap}}
.dot{{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:middle}}
.rate,.num{{text-align:right;width:50px}}.num.g{{color:var(--green)}}.num.r{{color:var(--red)}}
.tag-red{{color:var(--red);font-weight:600}}
.scope-tag{{display:inline-block;background:var(--surface);border:1px solid var(--border);border-radius:6px;padding:.25rem .6rem;margin:.2rem;font-size:.82rem}}
.empty-state{{text-align:center;padding:3rem;color:var(--text2)}}
.empty-state code{{background:var(--surface);padding:.2rem .5rem;border-radius:4px}}
.footer{{text-align:center;color:var(--text2);font-size:.72rem;margin-top:2.5rem;padding-top:.75rem;border-top:1px solid var(--border)}}
</style>
</head>
<body>
<div class="container">
  <h1>📊 Skill Score Report</h1>
  <p class="subtitle">用户: {user_id} &nbsp;|&nbsp; 生成时间: {generated_at}</p>

  <!-- 日期筛选栏 -->
  <div class="filter-bar">
    <label>日期范围:</label>
    <input type="date" id="dateFrom">
    <span style="color:var(--text2)">—</span>
    <input type="date" id="dateTo">
    <button class="btn" onclick="applyFilter()">筛选</button>
    <div class="quick-btns">
      <button class="btn btn-outline" onclick="setRange(7)">近 7 天</button>
      <button class="btn btn-outline" onclick="setRange(14)">近 14 天</button>
      <button class="btn btn-outline" onclick="setRange(30)">近 30 天</button>
      <button class="btn btn-outline" onclick="setRange(0)">全部</button>
    </div>
  </div>

  <!-- 概览区 -->
  <div class="overview">
    <div class="num-cards" id="numCards"></div>
    <div class="donuts" id="donuts"></div>
  </div>

  <!-- 图表区 -->
  <div class="charts">
    <div class="chart-box">
      <div class="chart-title">📈 每日调用趋势</div>
      <div id="lineChart"></div>
    </div>
    <div class="chart-box">
      <div class="chart-title">🏆 Top Skill 调用次数</div>
      <div id="barChart"></div>
    </div>
  </div>

  <!-- 详细表格 -->
  <h2 class="section-title">📋 Skill 详细指标</h2>
  <div id="detailTable"></div>

  <h2 class="section-title">📦 作用域分布</h2>
  <div id="scopeDist"></div>

  <div class="footer">Skill Score &mdash; 本地采集 &amp; 静态报告</div>
</div>

<script>
// 内联数据
const ALL_RUNS = {runs_json};
const COLORS = [
  '#38bdf8','#4ade80','#fbbf24','#f87171','#a78bfa',
  '#fb923c','#2dd4bf','#f472b6','#818cf8','#34d399',
  '#e879f9','#facc15','#60a5fa','#c084fc','#fb7185','#a3e635'
];

// 初始化日期范围
function initDates() {{
  const dates = ALL_RUNS.map(r => (r.timestamp||'').slice(0,10)).filter(Boolean).sort();
  if (dates.length) {{
    document.getElementById('dateFrom').value = dates[0];
    document.getElementById('dateTo').value = dates[dates.length-1];
  }} else {{
    const today = new Date().toISOString().slice(0,10);
    document.getElementById('dateFrom').value = today;
    document.getElementById('dateTo').value = today;
  }}
}}

// 快捷按钮
function setRange(days) {{
  const to = new Date();
  document.getElementById('dateTo').value = fmt(to);
  if (days === 0) {{
    const dates = ALL_RUNS.map(r=>(r.timestamp||'').slice(0,10)).filter(Boolean).sort();
    document.getElementById('dateFrom').value = dates.length ? dates[0] : fmt(to);
  }} else {{
    const from = new Date(to); from.setDate(from.getDate() - days + 1);
    document.getElementById('dateFrom').value = fmt(from);
  }}
  applyFilter();
}}

function fmt(d) {{ return d.toISOString().slice(0,10); }}

// 筛选并重绘
function applyFilter() {{
  const from = document.getElementById('dateFrom').value;
  const to = document.getElementById('dateTo').value;
  const runs = ALL_RUNS.filter(r => {{
    const d = (r.timestamp||'').slice(0,10);
    if (!d) return true;
    return d >= from && d <= to;
  }});
  render(runs, from, to);
}}

// ==================== 统计 ====================
function analyze(runs) {{
  const total = runs.length;
  const success = runs.filter(r=>r.runSuccess).length;
  const fail = total - success;
  const auto = runs.filter(r=>r.autoCompleted).length;
  const manual = total - auto;
  const incident = runs.filter(r=>r.introducedIncident).length;
  const rollback = runs.filter(r=>r.rolledBack).length;

  // 按 skill 统计
  const skillMap = {{}};
  runs.forEach(r => {{
    const n = r.skill;
    if (!skillMap[n]) skillMap[n] = {{count:0,success:0,fail:0,auto:0,manual:0,incident:0,rollback:0}};
    const d = skillMap[n]; d.count++;
    r.runSuccess ? d.success++ : d.fail++;
    r.autoCompleted ? d.auto++ : d.manual++;
    if (r.introducedIncident) d.incident++;
    if (r.rolledBack) d.rollback++;
  }});
  const skills = Object.entries(skillMap).map(([n,d])=>({{name:n,...d}})).sort((a,b)=>b.count-a.count);

  // 作用域
  const scopes = {{}};
  runs.forEach(r => {{ const s=r.scope||'unknown'; scopes[s]=(scopes[s]||0)+1; }});

  return {{total,success,fail,auto,manual,incident,rollback,skills,scopes,
           sr: total ? Math.round(success/total*1000)/10 : 0,
           ar: total ? Math.round(auto/total*1000)/10 : 0}};
}}

// ==================== 渲染 ====================
function render(runs, from, to) {{
  const s = analyze(runs);
  renderCards(s);
  renderDonuts(s);
  renderLineChart(runs, from, to);
  renderBarChart(s.skills);
  renderTable(s.skills);
  renderScopes(s.scopes);
}}

function renderCards(s) {{
  document.getElementById('numCards').innerHTML = `
    <div class="card"><div class="value">${{s.total}}</div><div class="label">总调用</div></div>
    <div class="card"><div class="value green">${{s.success}}</div><div class="label">成功</div></div>
    <div class="card"><div class="value red">${{s.fail}}</div><div class="label">失败</div></div>
    <div class="card"><div class="value">${{s.auto}}</div><div class="label">自动完成</div></div>
    <div class="card"><div class="value yellow">${{s.manual}}</div><div class="label">人工介入</div></div>
    <div class="card"><div class="value">${{s.skills.length}}</div><div class="label">Skill 种类</div></div>`;
}}

function svgDonut(pct, label, color) {{
  const r=44, c=2*Math.PI*r, f=c*pct/100, g=c-f;
  return `<svg width="120" height="120" viewBox="0 0 100 100">
    <circle cx="50" cy="50" r="${{r}}" fill="none" stroke="#334155" stroke-width="8"/>
    <circle cx="50" cy="50" r="${{r}}" fill="none" stroke="${{color}}" stroke-width="8"
      stroke-dasharray="${{f.toFixed(1)}} ${{g.toFixed(1)}}" stroke-linecap="round" transform="rotate(-90 50 50)"/>
    <text x="50" y="46" text-anchor="middle" fill="#e2e8f0" font-size="18" font-weight="700">${{pct}}%</text>
    <text x="50" y="62" text-anchor="middle" fill="#94a3b8" font-size="9">${{label}}</text>
  </svg>`;
}}

function renderDonuts(s) {{
  document.getElementById('donuts').innerHTML = svgDonut(s.sr,'成功率','#4ade80') + svgDonut(s.ar,'自动完成','#38bdf8');
}}

// 折线图
function renderLineChart(runs, from, to) {{
  // 生成日期序列
  const days = [];
  const d = new Date(from);
  const end = new Date(to);
  while (d <= end) {{ days.push(fmt(d)); d.setDate(d.getDate()+1); }}
  if (!days.length) {{ document.getElementById('lineChart').innerHTML=''; return; }}

  // 统计每日调用
  const daily = {{}};
  days.forEach(d => daily[d]=0);
  runs.forEach(r => {{ const d=(r.timestamp||'').slice(0,10); if(daily[d]!==undefined) daily[d]++; }});
  const values = days.map(d=>daily[d]);

  const w=700,h=200,pl=40,pr=20,pt=20,pb=40;
  const cw=w-pl-pr, ch=h-pt-pb, n=days.length;
  let yMax = Math.max(...values,1);
  yMax = yMax<=5?5:yMax<=10?10:Math.ceil(yMax/5)*5;

  const pts = values.map((v,i)=>{{
    const x = pl + (n>1 ? i/(n-1)*cw : cw/2);
    const y = pt + ch - (v/yMax)*ch;
    return [x,y];
  }});

  const line = pts.map(([x,y],i)=>`${{i?'L':'M'}}${{x.toFixed(1)}},${{y.toFixed(1)}}`).join(' ');
  const area = line + ` L${{pts[pts.length-1][0].toFixed(1)}},${{pt+ch}} L${{pts[0][0].toFixed(1)}},${{pt+ch}} Z`;

  // X 轴标签
  const step = Math.max(1, Math.floor(n/6));
  let xLabels = '';
  for (let i=0;i<n;i+=step) {{
    const x = pl + (n>1 ? i/(n-1)*cw : cw/2);
    xLabels += `<text x="${{x.toFixed(0)}}" y="${{h-5}}" text-anchor="middle" fill="#94a3b8" font-size="10">${{days[i].slice(5)}}</text>`;
  }}

  // Y 轴
  let yLabels = '';
  for (let i=0;i<5;i++) {{
    const val = Math.round(yMax*i/4);
    const y = pt + ch - (val/yMax)*ch;
    yLabels += `<text x="${{pl-8}}" y="${{y+4}}" text-anchor="end" fill="#94a3b8" font-size="10">${{val}}</text>`;
    yLabels += `<line x1="${{pl}}" y1="${{y}}" x2="${{w-pr}}" y2="${{y}}" stroke="#334155" stroke-width="0.5"/>`;
  }}

  const dots = pts.map(([x,y])=>`<circle cx="${{x.toFixed(1)}}" cy="${{y.toFixed(1)}}" r="3" fill="#38bdf8"/>`).join('');

  document.getElementById('lineChart').innerHTML = `
    <svg width="100%" viewBox="0 0 ${{w}} ${{h}}" style="max-width:${{w}}px">
      <defs><linearGradient id="ag" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#38bdf8" stop-opacity="0.3"/>
        <stop offset="100%" stop-color="#38bdf8" stop-opacity="0.02"/>
      </linearGradient></defs>
      ${{yLabels}}${{xLabels}}
      <path d="${{area}}" fill="url(#ag)"/>
      <path d="${{line}}" fill="none" stroke="#38bdf8" stroke-width="2" stroke-linejoin="round"/>
      ${{dots}}
    </svg>`;
}}

// 横向柱状图
function renderBarChart(skills) {{
  const items = skills.slice(0,10);
  if (!items.length) {{ document.getElementById('barChart').innerHTML=''; return; }}
  const barH=28, gap=8, labelW=120, chartW=480, totalW=labelW+chartW+50;
  const totalH = items.length*(barH+gap)+10;
  const maxVal = items[0].count||1;

  let bars = '';
  items.forEach((s,i) => {{
    const y = i*(barH+gap)+5;
    const bw = Math.max(4, s.count/maxVal*chartW);
    const c = COLORS[i%COLORS.length];
    bars += `<text x="${{labelW-8}}" y="${{y+barH/2+4}}" text-anchor="end" fill="#e2e8f0" font-size="12">${{esc(s.name)}}</text>`;
    bars += `<rect x="${{labelW}}" y="${{y}}" width="${{bw.toFixed(0)}}" height="${{barH}}" rx="4" fill="${{c}}" opacity="0.85"/>`;
    bars += `<text x="${{labelW+bw+6}}" y="${{y+barH/2+4}}" fill="#94a3b8" font-size="11">${{s.count}}</text>`;
  }});

  document.getElementById('barChart').innerHTML =
    `<svg width="100%" viewBox="0 0 ${{totalW}} ${{totalH}}" style="max-width:${{totalW}}px">${{bars}}</svg>`;
}}

// 详细表格
function renderTable(skills) {{
  if (!skills.length) {{ document.getElementById('detailTable').innerHTML='<div class="empty-state">无数据</div>'; return; }}
  let rows = '';
  skills.forEach((s,i) => {{
    const sr = s.count ? Math.round(s.success/s.count*1000)/10 : 0;
    const inc = s.incident ? `<span class="tag-red">${{s.incident}}</span>` : '0';
    const rb = s.rollback ? `<span class="tag-red">${{s.rollback}}</span>` : '0';
    const c = COLORS[(i+1)%COLORS.length];
    rows += `<tr>
      <td class="rank">#${{i+1}}</td>
      <td class="skill-name"><span class="dot" style="background:${{c}}"></span>${{esc(s.name)}}</td>
      <td class="num">${{s.count}}</td>
      <td class="num g">${{s.success}}</td>
      <td class="num r">${{s.fail}}</td>
      <td class="rate">${{sr}}%</td>
      <td class="num">${{s.auto}}</td>
      <td class="num">${{s.manual}}</td>
      <td class="num">${{inc}}</td>
      <td class="num">${{rb}}</td>
    </tr>`;
  }});
  document.getElementById('detailTable').innerHTML = `<table>
    <thead><tr><th>#</th><th>Skill</th><th>调用</th><th>成功</th><th>失败</th><th>成功率</th><th>自动</th><th>人工</th><th>事故</th><th>回滚</th></tr></thead>
    <tbody>${{rows}}</tbody></table>`;
}}

// 作用域
function renderScopes(scopes) {{
  document.getElementById('scopeDist').innerHTML =
    Object.entries(scopes).map(([k,v])=>`<span class="scope-tag">${{esc(k)}}: ${{v}}</span>`).join('');
}}

function esc(s) {{ return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }}

// 启动
initDates();
applyFilter();
</script>
</body>
</html>"""


def main():
    """主入口"""
    import argparse
    parser = argparse.ArgumentParser(description="生成 Skill Score 静态 HTML 报告")
    parser.add_argument("-o", "--output", default=DEFAULT_OUTPUT, help="输出文件路径")
    parser.add_argument("--open", action="store_true", help="生成后自动在浏览器中打开")
    args = parser.parse_args()

    data = load_data()
    html = generate_html(data)

    output_path = os.path.expanduser(args.output)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[skill-score] 报告已生成: {output_path}")

    if args.open:
        webbrowser.open(f"file://{os.path.abspath(output_path)}")


if __name__ == "__main__":
    main()
