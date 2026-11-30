"""换气排期的网页渲染。"""
import json
from html import escape

from score.breath import store
from score.breath.service import BreathDesk, PlanView, eligible_beats_for
from score.edition.snapshot import EditionSnapshot
from score.web.navigation import edition_url, page


RULES = (
    '每条换气申请在含首尾的拍窗内安排一拍，只能选该声部没有唱词的拍；'
    '同一拍最多安排一个声部，同声部各条申请各占不同拍。'
    '一轮改窗为所有申请重新找齐位置，仍可变更的已排拍位可以挪动；'
    '排不齐时整轮拒绝并列出冲突申请与拍窗，原表继续生效。'
    '已开唱小节的安排不再增减或挪动；领表后改窗可保护已领拍位，或换发新表并标明旧表失效。'
    '可选拍只取自定稿快照，修改工作谱不改变定稿里的可选拍。'
)


def _beat_options(snapshot: EditionSnapshot, voice: str, bar: str, selected: int | None = None) -> str:
    options = []
    for beat in eligible_beats_for(snapshot, voice, bar):
        chosen = ' selected' if selected == beat else ''
        options.append(f'<option value="{beat}"{chosen}>第 {beat + 1} 拍</option>')
    return ''.join(options)


def _bar_choices(snapshot: EditionSnapshot, selected: str | None = None) -> str:
    bars = []
    seen = set()
    for column in snapshot.grid.columns:
        if column.bar in seen:
            continue
        seen.add(column.bar)
        chosen = ' selected' if selected == column.bar else ''
        bars.append(f'<option value="{escape(column.bar)}"{chosen}>{escape(column.bar)} 小节</option>')
    return ''.join(bars)


def _voice_choices(snapshot: EditionSnapshot, selected: str | None = None) -> str:
    choices = []
    for voice in snapshot.grid.voices:
        chosen = ' selected' if selected == voice.id else ''
        choices.append(f'<option value="{escape(voice.id)}"{chosen}>{escape(voice.name)}（{escape(voice.id)}）</option>')
    return ''.join(choices)


def _placement_rows(desk: BreathDesk) -> str:
    if desk.active_plan is None:
        return '<p id="no-plan">还没有生效的换气表。</p>'
    app_by_id = {row.app_id: row for row in desk.applications}
    lines = []
    for placement in desk.active_plan.placements:
        application = app_by_id[placement.app_id]
        locked = application.bar in desk.started_bars
        badge = '<span class="badge locked">已开唱锁定</span>' if locked else ''
        lines.append(
            '<tr class="breath-row" data-app="{app_id}">'
            '<td class="cell-app" data-app="{app_id}">{app_id}</td>'
            '<td class="cell-voice" data-voice="{voice}">{voice}</td>'
            '<td class="cell-bar" data-bar="{bar}">{bar}</td>'
            '<td class="cell-beat" data-bar="{bar}" data-beat="{beat}">{beat_display}</td>'
            '<td>{window}</td><td>{status}</td></tr>'.format(
                voice=escape(placement.voice),
                bar=escape(placement.bar),
                beat=placement.beat,
                app_id=placement.app_id,
                beat_display=f'第 {placement.beat + 1} 拍',
                window=f'第 {application.first_beat + 1} 至 {application.last_beat + 1} 拍',
                status=badge or '<span class="badge">可变更</span>',
            )
        )
    return (
        '<table id="breath-plan"><thead><tr><th>申请</th><th>声部</th><th>小节</th>'
        '<th>排定拍</th><th>当前拍窗</th><th>状态</th></tr></thead><tbody>'
        + ''.join(lines) + '</tbody></table>'
    )


def _eligibility_map(snapshot: EditionSnapshot) -> dict[str, dict[str, list[int]]]:
    voices = [voice.id for voice in snapshot.grid.voices]
    bars = list(dict.fromkeys(column.bar for column in snapshot.grid.columns))
    return {
        voice: {bar: list(eligible_beats_for(snapshot, voice, bar)) for bar in bars}
        for voice in voices
    }


def _application_forms(desk: BreathDesk) -> str:
    snapshot = desk.snapshot
    first_voice = snapshot.grid.voices[0].id
    first_bar = snapshot.grid.columns[0].bar
    eligibility = json.dumps(_eligibility_map(snapshot), ensure_ascii=False).replace('<', '\\u003c')
    add_form = f'''
    <form class="edit-form" method="post" action="/breath/apply" id="apply-form"
          data-eligibility='{eligibility}'>
      <h2>登记换气申请</h2>
      <input type="hidden" name="edition" value="{desk.edition_number}">
      <label>声部<select name="voice">{_voice_choices(snapshot)}</select></label>
      <label>小节<select name="bar">{_bar_choices(snapshot)}</select></label>
      <label>拍窗首拍<select name="first_beat">{_beat_options(snapshot, first_voice, first_bar)}</select></label>
      <label>拍窗尾拍<select name="last_beat">{_beat_options(snapshot, first_voice, first_bar)}</select></label>
      <button type="submit">登记并重排</button>
    </form>
    <script>
    (function () {{
      var form = document.getElementById('apply-form');
      var map = JSON.parse(form.dataset.eligibility);
      var voice = form.elements.voice, bar = form.elements.bar;
      var first = form.elements.first_beat, last = form.elements.last_beat;
      function fill() {{
        var beats = (map[voice.value] || {{}})[bar.value] || [];
        [first, last].forEach(function (select) {{
          var current = select.value;
          select.innerHTML = beats.map(function (beat) {{
            return '<option value="' + beat + '">第 ' + (beat + 1) + ' 拍</option>';
          }}).join('');
          if (beats.map(String).indexOf(current) >= 0) select.value = current;
        }});
      }}
      voice.addEventListener('change', fill);
      bar.addEventListener('change', fill);
    }})();
    </script>'''
    change_forms = []
    for application in desk.applications:
        locked = application.bar in desk.started_bars
        disabled = ' disabled' if locked else ''
        options_first = _beat_options(snapshot, application.voice, application.bar, application.first_beat)
        options_last = _beat_options(snapshot, application.voice, application.bar, application.last_beat)
        change_forms.append(f'''
    <form class="edit-form" method="post" action="/breath/window" id="window-form-{application.app_id}" data-app="{application.app_id}">
      <h2>申请 {application.app_id} 改窗 · {escape(application.voice)} · 小节 {escape(application.bar)}</h2>
      <input type="hidden" name="edition" value="{desk.edition_number}">
      <input type="hidden" name="app_id" value="{application.app_id}">
      <label>新拍窗首拍<select name="first_beat"{disabled}>{options_first}</select></label>
      <label>新拍窗尾拍<select name="last_beat"{disabled}>{options_last}</select></label>
      <label>冲突处理
        <select name="mode"{disabled}>
          <option value="protect">保护已领拍位，拒绝冲突修改</option>
          <option value="reissue">换发新表，旧表标明失效</option>
        </select>
      </label>
      <button type="submit"{disabled}>提交改窗</button>
    </form>''')
    start_forms = []
    seen = set()
    for column in snapshot.grid.columns:
        if column.bar in seen:
            continue
        seen.add(column.bar)
        locked = column.bar in desk.started_bars
        if locked:
            start_forms.append(f'<li>小节 {escape(column.bar)}：<strong>已开唱</strong>，安排锁定</li>')
        else:
            start_forms.append(
                f'<li><form method="post" action="/breath/start" id="start-form-{escape(column.bar)}">'
                f'<input type="hidden" name="edition" value="{desk.edition_number}">'
                f'<input type="hidden" name="bar" value="{escape(column.bar)}">'
                f'小节 {escape(column.bar)} <button type="submit">指挥标记已开唱</button></form></li>'
            )
    pickup_forms = []
    for voice in snapshot.grid.voices:
        pickup_forms.append(f'''
    <form class="edit-form" method="post" action="/breath/pickup" id="pickup-form-{escape(voice.id)}">
      <h2>{escape(voice.name)}领表</h2>
      <input type="hidden" name="edition" value="{desk.edition_number}">
      <input type="hidden" name="voice" value="{escape(voice.id)}">
      <label>领表意愿
        <select name="protected">
          <option value="0">普通领取</option>
          <option value="1">领取并要求保护我的拍位</option>
        </select>
      </label>
      <button type="submit">领取本声部换气表</button>
    </form>''')
    history = []
    for plan in desk.plans:
        status_text = {
            store.PLAN_ACTIVE: '生效中',
            store.PLAN_SUPERSEDED: f'已被表 {plan.superseded_by} 替代（失效）',
            store.PLAN_REJECTED: '排不齐被拒绝（原表继续生效）',
        }[plan.status]
        history.append(
            f'<li><a href="/breath/plan?edition={desk.edition_number}&plan={plan.plan_id}">'
            f'第 {plan.round} 轮 · 表 {plan.plan_id}</a>：{status_text}</li>'
        )
    history_html = '<ul id="plan-history">' + ''.join(history) + '</ul>' if history else '<p>暂无轮次。</p>'
    pickup_lines = [
        f'<li>{escape(pickup.voice)} 领取表 {pickup.plan_id}（{"受保护" if pickup.protected else "普通"}）</li>'
        for pickup in desk.pickups
    ]
    pickup_html = '<ul id="active-pickups">' + ''.join(pickup_lines) + '</ul>' if pickup_lines else '<p>还没有人领表。</p>'
    return f'''
<section class="edit-forms">
  {add_form}
  {''.join(change_forms)}
</section>
<h2>指挥开唱标记</h2><ul id="start-list">{''.join(start_forms)}</ul>
<h2>团员领表</h2><section class="edit-forms">{''.join(pickup_forms)}</section>
<h2>领取记录</h2>{pickup_html}
<h2>换气表历史（按原编号查阅）</h2>{history_html}'''


def render_desk(desk: BreathDesk) -> str:
    body = f'''
<section id="breath-desk" data-edition="{desk.edition_number}">
<h1>换气排期台 · 定稿 {desk.edition_number}</h1>
<p><a href="{escape(edition_url(desk.edition_number))}">返回定稿拍格</a></p>
<section id="breath-rules" class="notice saved"><h2>公开采用的规则</h2><p>{escape(RULES)}</p></section>
<h2>当前生效换气表</h2>
{_placement_rows(desk)}
{_application_forms(desk)}
</section>'''
    return page('换气排期台', body)


def render_plan_view(edition: int, plan_view: PlanView, snapshot: EditionSnapshot) -> str:
    app_rows = {}
    rows = []
    for placement in plan_view.placements:
        rows.append(
            f'<tr data-voice="{escape(placement.voice)}" data-bar="{escape(placement.bar)}" '
            f'data-beat="{placement.beat}"><td>{placement.app_id}</td>'
            f'<td>{escape(placement.voice)}</td><td>{escape(placement.bar)}</td>'
            f'<td>第 {placement.beat + 1} 拍</td></tr>'
        )
    table = (
        '<table id="breath-plan-view"><thead><tr><th>申请</th><th>声部</th><th>小节</th><th>排定拍</th>'
        '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table>'
    ) if rows else '<p id="plan-empty">该轮没有排定任何拍位。</p>'
    status_text = {
        store.PLAN_ACTIVE: '生效中',
        store.PLAN_SUPERSEDED: f'已被表 {plan_view.plan.superseded_by} 替代，旧表失效但按原编号保留',
        store.PLAN_REJECTED: '该轮排不齐被拒绝，原表继续生效',
    }[plan_view.plan.status]
    conflicts = ''
    if plan_view.conflict_lines:
        conflicts = ('<section class="notice conflict" id="plan-conflicts"><h2>冲突申请与拍窗</h2><ul>'
                     + ''.join(f'<li>{escape(line)}</li>' for line in plan_view.conflict_lines)
                     + '</ul></section>')
    body = f'''
<section id="breath-plan-page" data-edition="{edition}" data-plan="{plan_view.plan.plan_id}"
         data-status="{escape(plan_view.plan.status)}">
<h1>换气表 {plan_view.plan.plan_id} · 第 {plan_view.plan.round} 轮</h1>
<p>定稿 {edition} · 状态：<strong id="plan-status">{escape(status_text)}</strong></p>
{table}
{conflicts}
<p><a href="/breath?edition={edition}">返回换气排期台</a> ·
   <a href="{escape(edition_url(edition))}">查看定稿拍格</a></p>
</section>'''
    return page('换气表', body)


def render_pickup(edition: int, voice: str, plan_view: PlanView, protected: bool) -> str:
    rows = [
        placement for placement in plan_view.placements if placement.voice == voice
    ]
    lines = ''.join(
        f'<tr data-bar="{escape(item.bar)}" data-beat="{item.beat}">'
        f'<td>{escape(item.bar)}</td><td>第 {item.beat + 1} 拍</td><td>申请 {item.app_id}</td></tr>'
        for item in rows
    )
    table = (
        '<table id="pickup-table"><thead><tr><th>小节</th><th>换气拍</th><th>出处</th></tr></thead>'
        f'<tbody>{lines}</tbody></table>'
    ) if lines else '<p id="pickup-empty">本声部在当前表里没有换气申请。</p>'
    mode = '已要求保护拍位' if protected else '普通领取'
    body = f'''
<section id="breath-pickup" data-edition="{edition}" data-voice="{escape(voice)}"
         data-plan="{plan_view.plan.plan_id}">
<h1>{escape(voice)} 声部换气表 · 表 {plan_view.plan.plan_id}</h1>
<p>领取方式：{mode}。领表恰逢改排时同样按公开规则办理：改窗可保护此拍位，或换发并将本表标失效。</p>
{table}
<p><a href="/breath?edition={edition}">返回换气排期台</a></p>
</section>'''
    return page('声部换气表', body)
