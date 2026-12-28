#!/usr/bin/env python3
"""从飞书多维表格拉取活动数据，更新官网 index.html 中的 const events 数组。

同步字段：issue / date / title / desc / speaker / speakerBio / time
环境变量：
  FEISHU_APP_ID / FEISHU_APP_SECRET  （必填，飞书自建应用凭证）
  FEISHU_BASE_TOKEN                  （可选，默认杭州AI研习社 Base）
  FEISHU_ACTIVITY_TABLE              （可选，默认活动计划表）
  FEISHU_TEACHER_TABLE               （可选，默认讲师介绍表）
  INDEX_PATH                         （可选，默认 index.html）
"""
import datetime
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = 'https://open.feishu.cn/open-apis'
APP_ID = os.environ.get('FEISHU_APP_ID', '')
APP_SECRET = os.environ.get('FEISHU_APP_SECRET', '')
BASE_TOKEN = os.environ.get('FEISHU_BASE_TOKEN', 'I1JbbL0XXaoFIGsBMlvcPgmAnjg')
ACTIVITY_TABLE = os.environ.get('FEISHU_ACTIVITY_TABLE', 'tblB386GfKT8yZSO')
TEACHER_TABLE = os.environ.get('FEISHU_TEACHER_TABLE', 'tbls1pI1KMeFrq88')
INDEX_PATH = os.environ.get('INDEX_PATH', 'index.html')
DEFAULT_TIME = '下午 14:00-16:30'


def api(method, path, token=None, data=None):
    headers = {'Content-Type': 'application/json; charset=utf-8'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    body = json.dumps(data).encode('utf-8') if data is not None else None
    req = urllib.request.Request(BASE + path, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f'Feishu API {method} {path} failed: {e.code} {e.read().decode()}')


def get_token():
    if not APP_ID or not APP_SECRET:
        raise RuntimeError('Missing FEISHU_APP_ID / FEISHU_APP_SECRET')
    res = api('POST', '/auth/v3/tenant_access_token/internal', data={
        'app_id': APP_ID, 'app_secret': APP_SECRET})
    if res.get('code') != 0:
        raise RuntimeError('Cannot get tenant_access_token: ' + str(res))
    return res['tenant_access_token']


def fetch_records(token, table_id):
    items = []
    page_token = ''
    while True:
        path = f'/bitable/v1/apps/{BASE_TOKEN}/tables/{table_id}/records?page_size=100'
        if page_token:
            path += '&page_token=' + urllib.parse.quote(page_token)
        res = api('GET', path, token=token)
        if res.get('code') != 0:
            raise RuntimeError(f'Cannot read table {table_id}: {res.get("code")} {res.get("msg")}')
        data = res.get('data') or {}
        items.extend(data.get('items') or [])
        if not data.get('has_more') or not data.get('page_token'):
            break
        page_token = data['page_token']
    return items


def clean_text(value):
    """把飞书文本/富文本/公式字段统一转成单行纯文本。"""
    if value is None:
        return ''
    if isinstance(value, str):
        return ' '.join(value.replace('\r', '').split()).strip()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return clean_text(' '.join(clean_text(x) for x in value))
    if isinstance(value, dict):
        return clean_text(value.get('text') or value.get('value') or value.get('name') or '')
    return str(value).strip()


def parse_date(raw):
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e11:
            ts /= 1000.0
        return datetime.datetime.fromtimestamp(
            ts, datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y-%m-%d')
    return clean_text(raw)[:10]


def main():
    token = get_token()

    teachers = {}
    teacher_bios = {}
    teacher_table_ok = True
    try:
        for rec in fetch_records(token, TEACHER_TABLE):
            f = rec.get('fields') or {}
            name = clean_text(f.get('讲师姓名')) or clean_text(f.get('姓名'))
            if name:
                teachers[rec['record_id']] = name
                teacher_bios[rec['record_id']] = clean_text(f.get('介绍'))
    except RuntimeError as exc:
        teacher_table_ok = False
        print(f'WARNING: teacher table unavailable ({exc}); using inline speaker fields.', file=sys.stderr)

    events = []
    for rec in fetch_records(token, ACTIVITY_TABLE):
        f = rec.get('fields') or {}
        title = clean_text(f.get('活动主题'))
        date = parse_date(f.get('活动日期'))
        if not title or '待定' in title or len(date) != 10:
            continue

        # 主讲老师：关联字段通常自带 text / text_arr，也可回退讲师表 record_id
        speaker_field = f.get('主讲老师') or []
        if isinstance(speaker_field, dict):
            speaker_field = [speaker_field]
        speaker = clean_text(speaker_field)
        record_ids = []
        for item in speaker_field:
            if isinstance(item, dict):
                record_ids.extend(item.get('record_ids') or [])
                if item.get('id'):
                    record_ids.append(item['id'])
        if not speaker:
            for rid in record_ids:
                if teachers.get(rid):
                    speaker = teachers[rid]
                    break

        # 分享人简介：优先活动表的「单选w」，为空则回退讲师表「介绍」
        speaker_bio = clean_text(f.get('单选w'))
        if not speaker_bio:
            for rid in record_ids:
                if teacher_bios.get(rid):
                    speaker_bio = teacher_bios[rid]
                    break

        events.append({
            'issue': clean_text(f.get('活动期数')),
            'date': date,
            'title': title,
            'desc': clean_text(f.get('主题描述')),
            'speaker': speaker,
            'speakerBio': speaker_bio,
            'time': clean_text(f.get('活动时间')) or DEFAULT_TIME,
        })

    events.sort(key=lambda x: x['date'], reverse=True)
    if not events:
        raise RuntimeError('No valid events fetched; aborting to avoid wiping the site')

    with open(INDEX_PATH, 'r', encoding='utf-8') as fp:
        html = fp.read()

    marker = 'const events='
    start = html.find(marker)
    if start < 0:
        raise RuntimeError('Marker "const events=" not found in ' + INDEX_PATH)
    arr_start = html.find('[', start)
    if arr_start < 0:
        raise RuntimeError('Cannot locate events array')
    old_events, consume = json.JSONDecoder().raw_decode(html[arr_start:])
    arr_end = arr_start + consume

    if not teacher_table_ok and isinstance(old_events, list):
        old_speakers = {}
        for ev in old_events:
            if isinstance(ev, dict) and ev.get('issue') and ev.get('date'):
                old_speakers[(ev['issue'], ev['date'])] = ev.get('speaker') or ''
        for ev in events:
            if not ev['speaker']:
                ev['speaker'] = old_speakers.get((ev['issue'], ev['date']), '')

    new_block = json.dumps(events, ensure_ascii=False, indent=1)
    new_html = html[:arr_start] + new_block + html[arr_end:]

    # 清理 GPT 版里硬编码的第24期修正语句，保证所有活动数据均来自飞书
    lines = new_html.splitlines(keepends=True)
    lines = [ln for ln in lines if not ln.startswith("const latest=events.find(")]
    new_html = ''.join(lines)

    if new_html == html:
        print(f'Up to date: {len(events)} events, no change written.')
        return

    with open(INDEX_PATH, 'w', encoding='utf-8') as fp:
        fp.write(new_html)
    print(f'Updated {INDEX_PATH}: {len(events)} events; with speaker={sum(1 for e in events if e["speaker"])}, '
          f'with bio={sum(1 for e in events if e["speakerBio"])}; '
          f'newest={events[0]["date"]} {events[0]["title"]}; oldest={events[-1]["date"]}')


if __name__ == '__main__':
    main()
