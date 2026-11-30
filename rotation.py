import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import random
import re
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from html import escape
from io import BytesIO
from urllib.parse import quote
from urllib.request import Request, urlopen
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

# 1. 페이지 설정
st.set_page_config(page_title="GM Manager Central", layout="wide")

st.markdown("""
    <style>
    .meal-bg { background-color: #ffff00 !important; color: black !important; font-weight: bold; }
    </style>
    """, unsafe_allow_html=True)

st.title("> HAUSNOWHERE SEOUL 플로어스케쥴 <")

# 🔗 매장 및 시트 설정
STORES = {
    "하우스 서울": {
        "ID": "19CvEiqbhPqNpz2KzcBQh7vVaH40O_ZuR6MFYdw98c5Q",
        "DAY_TYPES": {
            "평일": {"DB_GID": "738722894", "TO_GID": "1937392609"},
            "주말": {"DB_GID": "0", "TO_GID": "2126973547"},
        },
    },
    "하우스 도산": {
        "ID": "1nqSbhCPnO1o_vRSubJCuLjbbZxmtRMjioTtA_ZzzNLc",
        "DAY_TYPES": {
            "평일": {"DB_GID": "0", "TO_GID": "2126973547"},
            "주말": {"DB_GID": "0", "TO_GID": "2126973547"},
        },
    },
    "테스트": {
        "ID": "1qZp0-8sqjLN65gbLPObPDYVzNDuWZiPlik6FJAM3MWY",
        "DAY_TYPES": {
            "평일": {"DB_GID": "0", "TO_GID": "2126973547"},
            "주말": {"DB_GID": "0", "TO_GID": "2126973547"},
        },
    },
}

selected_store = st.sidebar.selectbox("🏠 담당 매장 선택", list(STORES.keys()))
selected_day_type = st.sidebar.radio("📅 운영 구분", ["평일", "주말"])

store_config = STORES[selected_store]
SHEET_ID = store_config["ID"]
day_type_config = store_config["DAY_TYPES"][selected_day_type]
DB_SHEET_GID = day_type_config["DB_GID"]
TO_SHEET_GID = day_type_config["TO_GID"]

def read_sheet_data(sheet_id, gid=None, sheet_name=None):
    if sheet_name:
        encoded_sheet_name = quote(sheet_name)
        url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:csv&sheet={encoded_sheet_name}"
    else:
        url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"
    # A stalled Google Sheets request must not leave the whole Cloud app
    # unresponsive. Fetch with a hard timeout, then let pandas parse bytes.
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=12) as response:
        csv_data = response.read()
    df = pd.read_csv(BytesIO(csv_data), skip_blank_lines=True, dtype=str)
    df.columns = [str(c).strip() for c in df.columns]
    return df.fillna("").replace(r'\.0$', '', regex=True)


@st.cache_data(ttl=300)
def load_sheet_bundle(sheet_id, db_gid, to_gid):
    sheet_specs = {
        "직원DB": {"gid": db_gid},
        "시간대별 TO": {"gid": to_gid},
        "도슨트": {"sheet_name": "도슨트"},
    }
    results = {}
    errors = []

    with ThreadPoolExecutor(max_workers=len(sheet_specs)) as executor:
        futures = {
            name: executor.submit(read_sheet_data, sheet_id, **spec)
            for name, spec in sheet_specs.items()
        }
        for name, future in futures.items():
            try:
                results[name] = future.result()
            except Exception as exc:
                results[name] = pd.DataFrame()
                errors.append(f"{name}: {exc}")

    return results["직원DB"], results["시간대별 TO"], results["도슨트"], errors


db_df, to_df, docent_df, sheet_errors = load_sheet_bundle(
    SHEET_ID, DB_SHEET_GID, TO_SHEET_GID
)
for sheet_error in sheet_errors:
    st.error(f"시트 로딩 실패: {sheet_error}")

if db_df.empty or to_df.empty:
    st.warning("직원DB 또는 시간대별 TO를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")
    if st.button("시트 다시 불러오기"):
        load_sheet_bundle.clear()
        st.rerun()
    st.stop()

def get_clean_time(val):
    val = str(val).strip()
    if not val: return None
    nums = re.findall(r'\d+', val)
    if not nums:
        return None

    hour = int(nums[0])
    lower_val = val.lower()
    is_pm = "오후" in val or "pm" in lower_val
    is_am = "오전" in val or "am" in lower_val

    if is_pm and hour < 12:
        hour += 12
    elif is_am and hour == 12:
        hour = 0

    return f"{hour:02d}:00"

def get_hour_from_time(val, default=None):
    clean = get_clean_time(val)
    if not clean:
        return default
    return int(clean.split(":")[0])

def build_work_range(in_val, out_val, default_in=11, default_out=21):
    in_hr = get_hour_from_time(in_val, default_in)
    out_hr = get_hour_from_time(out_val, default_out)
    if in_hr is None or out_hr is None:
        return None, None, None
    if out_hr <= in_hr:
        return None, in_hr, out_hr
    return range(in_hr, out_hr), in_hr, out_hr

def parse_time_list(value):
    text = str(value).strip()
    if not text:
        return []
    chunks = re.split(r'[,/\n;]+', text)
    times = []
    for chunk in chunks:
        clean = get_clean_time(chunk)
        if clean:
            times.append(clean)
    return sorted(set(times))

def is_counter_zone(zone_name):
    zone = str(zone_name).upper()
    return "카운터" in zone or "COUNTER" in zone or "1F-C" in zone or "2F-C" in zone

def is_flexible_zone(zone_name):
    zone = str(zone_name)
    return "유동" in zone

def get_zone_category(zone_name):
    zone = str(zone_name).upper()
    if is_counter_zone(zone_name):
        return "counter"
    if is_flexible_zone(zone_name):
        return "flex"
    if "2F" in zone or "2층" in zone:
        return "2f"
    if "1F" in zone or "1층" in zone:
        return "1f"
    return "other"

def get_floor_bucket(zone_name):
    if not zone_name:
        return None
    zone = str(zone_name)
    upper = zone.upper()
    if "1층" in zone or "1F" in upper:
        return "1f"
    if "2층" in zone or "2F" in upper:
        return "2f"
    if "카운터" in zone or "COUNTER" in upper:
        # default to whichever floor indicator is included
        if "2" in zone:
            return "2f"
        if "1" in zone:
            return "1f"
        return "counter"
    if "유동" in zone:
        if "2" in zone:
            return "2f"
        if "1" in zone:
            return "1f"
    return None

def get_zone_priority(zone_name):
    if is_counter_zone(zone_name):
        return 0
    if is_flexible_zone(zone_name):
        return 2
    return 1

def is_w_zone(zone_name):
    zone = str(zone_name).upper()
    return bool(re.search(r'(^|[^A-Z])W($|[^A-Z])', zone))

def is_photo_zone(zone_name):
    zone = str(zone_name).upper()
    return "PHOTO" in zone

def is_b1_zone(zone_name):
    zone = str(zone_name).upper()
    return "B1" in zone

def is_docent_zone(zone_name):
    zone = str(zone_name).strip()
    return "도슨트" in zone or "DOCENT" in zone.upper()

def get_special_zone_group(zone_name):
    if is_w_zone(zone_name):
        return "w"
    return None

def is_docent_assignment(value):
    return str(value).strip() == "도슨트"

def normalize_schedule_value(value):
    text = str(value)
    if text.strip() == "":
        return ""
    return text

def map_dataframe_cells(df, func):
    if hasattr(df, "map"):
        return df.map(func)
    return df.applymap(func)

def is_enabled_flag(value):
    return any(x in str(value).lower() for x in ['o', 'y', '1', 'v', '예'])

def pick_best_staff(zone_name, pool, previous_assignments):
    if not pool:
        return None

    candidates = list(pool)
    random.shuffle(candidates)

    if is_flexible_zone(zone_name):
        non_flexible_last = [
            name for name in candidates
            if not is_flexible_zone(previous_assignments.get(name))
        ]
        if non_flexible_last:
            candidates = non_flexible_last
    else:
        from_flexible_last = [
            name for name in candidates
            if is_flexible_zone(previous_assignments.get(name))
        ]
        if from_flexible_last:
            candidates = from_flexible_last

    non_consecutive = [
        name for name in candidates if previous_assignments.get(name) != zone_name
    ]
    if non_consecutive:
        candidates = non_consecutive

    return candidates[0] if candidates else None

# --- 기본 데이터 파싱 ---
def get_initial_staff(data):
    type_col = next((c for c in data.columns if '구분' in c), '구분')
    name_col = next((c for c in data.columns if '이름' in c), '이름')
    docent_cols = [c for c in data.columns if '도슨트' in str(c)]
    res = []
    for _, row in data.iterrows():
        name = str(row.get(name_col, "")).strip()
        stype = str(row.get(type_col, "")).strip()
        if name and any(kw in stype for kw in ['정직', '파트']):
            docent_times = []
            for docent_col in docent_cols:
                docent_times.extend(parse_time_list(row.get(docent_col, "")))
            res.append({
                "original_name": name,
                "type": '정직' if '정직' in stype else '파트',
                "in": get_clean_time(row.get('출근시간', '11')),
                "out": get_clean_time(row.get('퇴근시간', '21')),
                "meal1": get_clean_time(row.get('점심', '')),
                "meal2": get_clean_time(row.get('저녁', '')),
                "meal_p": get_clean_time(row.get('식사시간', '')),
                "can_counter": is_enabled_flag(row.get('카운터여부', 'X')),
                "can_flexible": is_enabled_flag(row.get('유동여부', 'X')),
                "docent_times": sorted(set(docent_times)),
            })
    return res

def get_docent_schedule(staff_rows, extra_data):
    primary_schedule = {
        staff["original_name"]: list(staff.get("docent_times", []))
        for staff in staff_rows
        if staff.get("docent_times")
    }

    if primary_schedule:
        return primary_schedule

    schedule = {}

    if extra_data.empty:
        return schedule

    name_col = next((c for c in extra_data.columns if '이름' in c), '이름')
    docent_cols = [c for c in extra_data.columns if '도슨트' in str(c)]
    if not docent_cols:
        return schedule

    for _, row in extra_data.iterrows():
        name = str(row.get(name_col, "")).strip()
        docent_times = []
        for docent_col in docent_cols:
            docent_times.extend(parse_time_list(row.get(docent_col, "")))
        if name:
            merged = sorted(set(schedule.get(name, []) + docent_times))
            if merged:
                schedule[name] = merged

    return schedule

raw_staff = get_initial_staff(db_df)
docent_schedule = get_docent_schedule(raw_staff, docent_df)

# --- 사이드바: 파트타이머 상세 조정 ---
st.sidebar.header("🕹️ 인원 관리")
use_docent_schedule = st.sidebar.checkbox("🎤 도슨트 일정 반영", value=True)
with st.sidebar.expander("🎤 도슨트 탭", expanded=False):
    st.caption("`도슨트`, `도슨트1`, `도슨트2`, `도슨트3` 컬럼을 모두 자동 인식합니다.")
    if docent_schedule:
        for docent_name, docent_times in sorted(docent_schedule.items()):
            st.write(f"{docent_name}: {', '.join(docent_times)}")
    else:
        st.caption("선택한 평일/주말 직원DB에 기록된 도슨트 시간이 없습니다.")

pt_list = [s for s in raw_staff if s['type'] == '파트']

pt_input_defaults = {
    s["original_name"]: {
        "in": s["in"] or "11:00",
        "out": s["out"] or "21:00",
        "meal": s["meal_p"] or "12:00",
    }
    for s in pt_list
}
pt_input_signature = json.dumps(
    {
        "store": selected_store,
        "day_type": selected_day_type,
        "defaults": pt_input_defaults,
    },
    ensure_ascii=False,
    sort_keys=True,
)

if st.session_state.get("pt_input_signature") != pt_input_signature:
    for pt_name, defaults in pt_input_defaults.items():
        st.session_state[f"in_{pt_name}"] = defaults["in"]
        st.session_state[f"out_{pt_name}"] = defaults["out"]
        st.session_state[f"meal_{pt_name}"] = defaults["meal"]
    st.session_state["pt_input_signature"] = pt_input_signature

selected_pt_names = st.sidebar.multiselect(
    "⏱️ 출근 파트타이머 선택",
    [s['original_name'] for s in pt_list],
    default=[s['original_name'] for s in pt_list],
    # Keep each store/day selection independent. Reusing one key causes
    # Streamlit to discard weekend names when switching from weekday data.
    key=f"selected_pt_names_{selected_store}_{selected_day_type}",
)

final_staff_configs = []

# 1. 정직원 처리 (조 이름 포함)
for s in [x for x in raw_staff if x['type'] == '정직']:
    work_range, in_hr, out_hr = build_work_range(s['in'], s['out'])
    if work_range is None:
        continue
    tag = "(A조)" if in_hr <= 10 else "(B조)"
    s['display_name'] = f"{s['original_name']}{tag}"
    s['meals'] = sorted({m for m in [s['meal1'], s['meal2']] if m})
    s['docent_times'] = docent_schedule.get(s['original_name'], []) if use_docent_schedule else []
    s['work_range'] = work_range
    s['in'] = f"{in_hr:02d}:00"
    s['out'] = f"{out_hr:02d}:00"
    final_staff_configs.append(s)

# 2. 파트타이머 처리 (조 이름 제외 + 사이드바 조정값 반영)
if selected_pt_names:
    st.sidebar.markdown("---")
    st.sidebar.subheader("📋 파트타이머 시간 조정")
    for pt_name in selected_pt_names:
        pt_origin = next(s for s in pt_list if s['original_name'] == pt_name)
        with st.sidebar.expander(f"👤 {pt_name}"):
            c1, c2 = st.columns(2)
            new_in = c1.text_input(f"출근", key=f"in_{pt_name}")
            new_out = c2.text_input(f"퇴근", key=f"out_{pt_name}")
            new_meal = st.text_input(f"식사", key=f"meal_{pt_name}")

            pt_copy = pt_origin.copy()
            work_range, in_hr, out_hr = build_work_range(new_in, new_out)

            if work_range is None:
                st.warning(f"{pt_name}: 출근/퇴근 시간을 다시 확인해 주세요.")
                continue

            pt_copy['display_name'] = pt_name # 조 태그 없음
            pt_copy['in'] = f"{in_hr:02d}:00"
            pt_copy['out'] = f"{out_hr:02d}:00"
            pt_copy['meal_p'] = get_clean_time(new_meal)
            pt_copy['meals'] = [pt_copy['meal_p']] if pt_copy['meal_p'] else []
            pt_copy['docent_times'] = docent_schedule.get(pt_copy['original_name'], []) if use_docent_schedule else []
            pt_copy['work_range'] = work_range
            final_staff_configs.append(pt_copy)

config_signature = json.dumps(
    {
        "store": selected_store,
        "day_type": selected_day_type,
        "staff": [
            {
                "name": s["display_name"],
                "type": s["type"],
                "in": s.get("in"),
                "out": s.get("out"),
                "meals": sorted(s.get("meals", [])),
                "docent_times": sorted(s.get("docent_times", [])),
                "can_counter": s.get("can_counter", False),
                "can_flexible": s.get("can_flexible", False),
            }
            for s in final_staff_configs
        ],
        "use_docent_schedule": use_docent_schedule,
        "docent_schedule": {name: sorted(times) for name, times in docent_schedule.items()},
    },
    ensure_ascii=False,
    sort_keys=True,
)

if st.session_state.get("config_signature") != config_signature:
    st.session_state.pop("result_df", None)
    st.session_state["config_signature"] = config_signature

staff_config_by_name = {s["display_name"]: s for s in final_staff_configs}

def enforce_priority_slots(df):
    enforced = df.copy()
    for staff_name, staff_config in staff_config_by_name.items():
        if staff_name not in enforced.index:
            continue
        for docent_slot in staff_config.get("docent_times", []):
            if docent_slot in enforced.columns:
                enforced.at[staff_name, docent_slot] = "도슨트"
        for meal_slot in staff_config.get("meals", []):
            if meal_slot in enforced.columns:
                enforced.at[staff_name, meal_slot] = "식사"
    return enforced

# --- 로테이션 엔진 ---
def run_rotation():
    working_names = [s['display_name'] for s in final_staff_configs]
    all_time_slots = [f"{h:02d}:00" for h in range(11, 21)]
    schedule_df = pd.DataFrame(index=all_time_slots, columns=working_names).fillna("-")
    all_zones = [c for c in to_df.columns if c != to_df.columns[0]]

    # TO 시트에 실제 존재하는 유동 구역만 사용
    flex_zones_in_to = [z for z in all_zones if is_flexible_zone(z)]
    flex_1f = next((z for z in flex_zones_in_to if "1" in z), None)
    flex_2f = next((z for z in flex_zones_in_to if "2" in z), None)

    staff_lookup = {s['display_name']: s for s in final_staff_configs}
    previous_assignments = {n: None for n in working_names}
    floor_state = {n: {"floor": None, "count": 0} for n in working_names}
    floor_1f_total = {n: 0 for n in working_names}  # 1층 총 배정 횟수
    special_zone_history = {n: {} for n in working_names}
    w_zone_hours = {n: 0 for n in working_names}
    counter_assignment_total = {n: 0 for n in working_names}
    counter_zone_assignment_total = {n: {} for n in working_names}
    counter_consecutive_hours = {n: 0 for n in working_names}
    MAX_1F = 3
    MAX_W_HOURS = 2
    MAX_CONSECUTIVE_COUNTER_HOURS = 1

    def get_zone_identity(zone_name):
        return str(zone_name).strip().upper()

    def is_part_timer(name):
        staff = staff_lookup.get(name, {})
        return staff.get("type") == "파트"

    def can_assign_zone(name, zone_name):
        special_group = get_special_zone_group(zone_name)
        zone_identity = get_zone_identity(zone_name)

        if special_group:
            previous_zone = special_zone_history[name].get(special_group)
            if previous_zone and previous_zone != zone_identity:
                return False

        if is_w_zone(zone_name) and w_zone_hours[name] >= MAX_W_HOURS:
            return False

        if is_counter_zone(zone_name) and counter_consecutive_hours[name] >= MAX_CONSECUTIVE_COUNTER_HOURS:
            return False

        return True

    def record_zone_assignment(name, zone_name):
        special_group = get_special_zone_group(zone_name)
        if special_group:
            special_zone_history[name][special_group] = get_zone_identity(zone_name)
        if is_w_zone(zone_name):
            w_zone_hours[name] += 1
        if is_counter_zone(zone_name):
            counter_assignment_total[name] += 1
            zone_identity = get_zone_identity(zone_name)
            counter_zone_assignment_total[name][zone_identity] = (
                counter_zone_assignment_total[name].get(zone_identity, 0) + 1
            )
            counter_consecutive_hours[name] += 1
        else:
            counter_consecutive_hours[name] = 0

    def pick_counter_staff(zone_name, candidates):
        if not candidates:
            return None

        zone_identity = get_zone_identity(zone_name)
        shuffled_candidates = list(candidates)
        random.shuffle(shuffled_candidates)

        def counter_score(name):
            return (
                counter_assignment_total[name],
                counter_zone_assignment_total[name].get(zone_identity, 0),
                counter_consecutive_hours[name],
                1 if previous_assignments.get(name) == zone_name else 0,
            )

        best_score = min(counter_score(name) for name in shuffled_candidates)
        best_candidates = [
            name for name in shuffled_candidates
            if counter_score(name) == best_score
        ]

        return best_candidates[0] if best_candidates else None

    def update_floor_state(name, zone):
        floor = get_floor_bucket(zone)
        state = floor_state[name]
        if not floor:
            state["floor"] = None
            state["count"] = 0
            return
        if floor == "1f":
            floor_1f_total[name] += 1
        if state["floor"] == floor:
            state["count"] += 1
        else:
            state["floor"] = floor
            state["count"] = 1

    def can_assign_same_floor(name, floor):
        if not floor:
            return True
        state = floor_state[name]
        return not (state["floor"] == floor and state["count"] >= 2)

    def parse_zone_capacity(raw_value):
        raw = str(raw_value).strip()
        if raw in ["", "0", "-", "nan"]:
            return 0
        return int(raw.split('-')[0]) if '-' in raw else int(float(raw or 0))

    def build_zone_assignment_plan(to_row):
        counter_pass = []
        other_first_pass = []
        other_extra_pass = []

        for zone_name in all_zones:
            capacity = parse_zone_capacity(to_row[zone_name].iloc[0])
            if capacity <= 0 or is_docent_zone(zone_name):
                continue
            if is_counter_zone(zone_name):
                counter_pass.extend([zone_name] * capacity)
            else:
                other_first_pass.append(zone_name)
                if capacity > 1:
                    other_extra_pass.extend([zone_name] * (capacity - 1))

        return counter_pass + other_first_pass + other_extra_pass

    def choose_staff_for_zone(zone_name, pool_names, current_zone_count, ignore_1f_limit=False):
        is_first_coverage_assignment = current_zone_count == 0
        zone_is_1f = get_floor_bucket(zone_name) == "1f"
        eligible = [
            n for n in pool_names
            if not (is_counter_zone(zone_name) and not staff_lookup[n]["can_counter"])
            and not (is_flexible_zone(zone_name) and not staff_lookup[n]["can_flexible"])
            and not (zone_is_1f and floor_1f_total[n] >= MAX_1F and not ignore_1f_limit)
            and can_assign_zone(n, zone_name)
        ]
        if is_b1_zone(zone_name):
            part_timer_eligible = [n for n in eligible if is_part_timer(n)]
            if part_timer_eligible:
                eligible = part_timer_eligible
        zone_floor = get_floor_bucket(zone_name)
        floor_filtered = [n for n in eligible if can_assign_same_floor(n, zone_floor)]
        working_candidates = floor_filtered or eligible
        if is_counter_zone(zone_name):
            chosen = pick_counter_staff(zone_name, working_candidates)
        else:
            chosen = pick_best_staff(
                zone_name,
                working_candidates,
                previous_assignments,
            )
        if not chosen and is_photo_zone(zone_name) and is_first_coverage_assignment:
            photo_fallback = [
                n for n in pool_names
                if can_assign_zone(n, zone_name)
            ]
            chosen = pick_best_staff(
                zone_name,
                photo_fallback,
                previous_assignments,
            )
        return chosen

    def assign_staff_to_zone(slot, zone_name, chosen_name, zone_assigned_count):
        schedule_df.at[slot, chosen_name] = zone_name
        previous_assignments[chosen_name] = zone_name
        record_zone_assignment(chosen_name, zone_name)
        zone_assigned_count[zone_name] = zone_assigned_count.get(zone_name, 0) + 1
        pool.remove(chosen_name)
        update_floor_state(chosen_name, zone_name)

    for slot in all_time_slots:
        hr = int(slot.split(":")[0])
        pool = []
        for s in final_staff_configs:
            if slot in s["meals"]:
                schedule_df.at[slot, s['display_name']] = "식사"
                floor_state[s['display_name']]['floor'] = None
                floor_state[s['display_name']]['count'] = 0
                counter_consecutive_hours[s['display_name']] = 0
            elif slot in s.get("docent_times", []):
                schedule_df.at[slot, s['display_name']] = "도슨트"
                floor_state[s['display_name']]['floor'] = None
                floor_state[s['display_name']]['count'] = 0
                counter_consecutive_hours[s['display_name']] = 0
            elif hr in s["work_range"]:
                pool.append(s['display_name'])
            else:
                schedule_df.at[slot, s['display_name']] = " "
                floor_state[s['display_name']]['floor'] = None
                floor_state[s['display_name']]['count'] = 0
                counter_consecutive_hours[s['display_name']] = 0
        
        random.shuffle(pool)
        to_row = to_df[to_df[to_df.columns[0]].str.contains(slot, na=False)]
        
        if not to_row.empty:
            zone_assignment_plan = build_zone_assignment_plan(to_row)
            zone_assigned_count = {}
            zone_required_capacity = {
                z: parse_zone_capacity(to_row[z].iloc[0])
                for z in all_zones
                if parse_zone_capacity(to_row[z].iloc[0]) > 0 and not is_docent_zone(z)
            }

            for z in zone_assignment_plan:
                current_count = zone_assigned_count.get(z, 0)
                chosen = choose_staff_for_zone(z, pool, current_count)
                if not chosen:
                    continue
                assign_staff_to_zone(slot, z, chosen, zone_assigned_count)

            # First pass can miss valid assignments because earlier choices tighten constraints.
            # Try one more sweep with the remaining pool before sending people to flexible / "-".
            if pool:
                remaining_zones = []
                for zone_name in all_zones:
                    required = zone_required_capacity.get(zone_name, 0)
                    assigned = zone_assigned_count.get(zone_name, 0)
                    if required > assigned:
                        remaining_zones.extend([zone_name] * (required - assigned))

                for z in remaining_zones:
                    chosen = choose_staff_for_zone(z, pool, zone_assigned_count.get(z, 0))
                    if not chosen:
                        chosen = choose_staff_for_zone(
                            z,
                            pool,
                            zone_assigned_count.get(z, 0),
                            ignore_1f_limit=True,
                        )
                    if not chosen:
                        continue
                    assign_staff_to_zone(slot, z, chosen, zone_assigned_count)

            flexible_pool = [n for n in pool if staff_lookup[n]["can_flexible"]]
            inflexible_pool = [n for n in pool if not staff_lookup[n]["can_flexible"]]

            for n in flexible_pool: # TO 시트에 있는 유동 구역만 사용
                if not flex_1f and not flex_2f:
                    # 유동 구역 자체가 없으면 미배정
                    schedule_df.at[slot, n] = "-"
                    previous_assignments[n] = None
                    floor_state[n]["floor"] = None
                    floor_state[n]["count"] = 0
                    continue

                current_assignments = [
                    val for val in schedule_df.loc[slot].tolist()
                    if str(val).strip() not in ["-", "", " ", "식사"]
                ]
                f1_cnt = sum(1 for val in current_assignments if get_zone_category(val) == "1f")
                f2_cnt = sum(1 for val in current_assignments if get_zone_category(val) == "2f")

                can_1f = flex_1f and floor_1f_total[n] < MAX_1F
                if can_1f and flex_2f:
                    flexible_zone = flex_1f if f1_cnt <= f2_cnt else flex_2f
                    if previous_assignments.get(n) == flexible_zone:
                        flexible_zone = flex_2f if flexible_zone == flex_1f else flex_1f
                    # 1층 선택됐는데 한도 초과면 2층으로
                    if flexible_zone == flex_1f and floor_1f_total[n] >= MAX_1F:
                        flexible_zone = flex_2f
                elif flex_2f:
                    flexible_zone = flex_2f
                elif can_1f:
                    flexible_zone = flex_1f
                else:
                    flexible_zone = flex_2f  # 한도 초과 시 2층으로 강제

                schedule_df.at[slot, n] = flexible_zone
                previous_assignments[n] = flexible_zone
                record_zone_assignment(n, flexible_zone)
                update_floor_state(n, flexible_zone)

            for n in inflexible_pool:
                schedule_df.at[slot, n] = "-"
                previous_assignments[n] = None
                floor_state[n]["floor"] = None
                floor_state[n]["count"] = 0
                counter_consecutive_hours[n] = 0
    return schedule_df

if st.sidebar.button("🚀 로테이션 자동 생성"):
    st.session_state.result_df = run_rotation()
    for state_key in list(st.session_state):
        if str(state_key).startswith(("manual_assignment_", "manual_row_assignment_")):
            st.session_state.pop(state_key, None)

# --- 화면 출력 ---
if 'result_df' in st.session_state:
    res = st.session_state.result_df
    st.write(f"### 📅 [{selected_store} / {selected_day_type}] 로테이션")
    st.caption("직원을 선택한 뒤 시간대별 드롭다운에서 구역을 변경할 수 있습니다. 적용 후 아래 컬러 현황표에 바로 반영됩니다.")
    display_df = map_dataframe_cells(res.transpose(), normalize_schedule_value)
    display_df.index.name = "직원명"
    zone_columns = [c for c in to_df.columns if c != to_df.columns[0]]
    edit_staff = st.selectbox(
        "수정할 직원",
        display_df.index.tolist(),
        key="manual_edit_staff",
    )
    assignment_options = list(dict.fromkeys(["-"] + zone_columns + ["식사", "도슨트"]))

    with st.form("manual_row_editor", clear_on_submit=False):
        edit_columns = st.columns(len(display_df.columns), gap="small")
        row_assignments = {}
        for column, edit_slot in zip(edit_columns, display_df.columns):
            current_assignment = normalize_schedule_value(display_df.at[edit_staff, edit_slot])
            assignment_key = f"manual_row_assignment_{edit_staff}_{edit_slot}"
            slot_options = list(assignment_options)
            if current_assignment not in slot_options:
                slot_options.insert(0, current_assignment)
            row_assignments[edit_slot] = column.selectbox(
                str(edit_slot),
                slot_options,
                index=slot_options.index(current_assignment),
                key=assignment_key,
                help="시간대별 TO 시트의 구역과 식사, 도슨트, 미배정(-) 중에서 선택합니다.",
            )
        apply_row_edits = st.form_submit_button(
            "이 직원의 전체 시간대 수정 적용",
            type="primary",
            use_container_width=True,
        )

    if apply_row_edits:
        for edit_slot, new_assignment in row_assignments.items():
            res.at[edit_slot, edit_staff] = normalize_schedule_value(new_assignment)
        st.session_state.result_df = res
        st.rerun()

    edited_df = enforce_priority_slots(display_df.copy())
    csv_bytes = edited_df.to_csv(index=True).encode('utf-8')
    file_name = f"rotation_{selected_store}_{selected_day_type}_{date.today():%Y%m%d}"

    def parse_required_count(raw_value):
        raw = str(raw_value).strip()
        if raw in ["", "0", "-", "nan"]:
            return 0
        return int(raw.split('-')[0]) if '-' in raw else int(float(raw or 0))

    def build_zone_coverage_summary(df):
        coverage_rows = []
        total_empty_zones = 0
        total_remaining_to = 0
        affected_times = set()

        active_zones = []
        for zone in zone_columns:
            if is_docent_zone(zone):
                continue
            for slot in df.columns:
                to_row = to_df[to_df[to_df.columns[0]].astype(str).str.contains(slot, na=False)]
                if to_row.empty:
                    continue
                required = parse_required_count(to_row[zone].iloc[0])
                if required > 0:
                    active_zones.append(zone)
                    break
        active_zones = list(dict.fromkeys(active_zones))

        for zone in active_zones:
            row = {"zone": zone}
            for slot in df.columns:
                to_row = to_df[to_df[to_df.columns[0]].astype(str).str.contains(slot, na=False)]
                if to_row.empty:
                    row[slot] = None
                    continue

                required = parse_required_count(to_row[zone].iloc[0])
                if required <= 0:
                    row[slot] = None
                    continue

                assigned = sum(1 for value in df[slot].tolist() if str(value).strip() == zone)
                remaining_to = max(required - assigned, 0)

                if assigned == 0:
                    total_empty_zones += 1
                    affected_times.add(slot)
                if remaining_to > 0:
                    total_remaining_to += remaining_to
                if assigned == 0:
                    affected_times.add(slot)

                row[slot] = {
                    "assigned": assigned,
                    "to": required,
                    "remaining_to": remaining_to,
                    "is_empty": assigned == 0,
                }

            coverage_rows.append(row)

        return coverage_rows, total_empty_zones, total_remaining_to, len(affected_times)

    def get_staff_color(name):
        s_info = next((s for s in final_staff_configs if s['display_name'] == name), None)
        if not s_info:
            return "#111827"
        if "(A조)" in name:
            return "#f97316"
        if "(B조)" in name:
            return "#2563eb"
        if s_info["type"] == '정직':
            return "#1d4ed8"
        return "#059669"

    def get_zone_background(value):
        text = str(value)
        low = text.lower()
        if "카운터" in low or "counter" in low:
            return "#ede9fe"
        if "2층" in low or "2f" in low:
            return "#fee2e2"
        if "1층" in low or "1f" in low:
            return "#dbeafe"
        return ""

    def excel_color(hex_color):
        return hex_color.replace("#", "").upper()

    def style_rotation_worksheet(ws, df):
        thin_side = Side(style="thin", color="DDDDDD")
        header_fill = PatternFill(fill_type="solid", fgColor=excel_color("#f8f9fa"))
        meal_fill = PatternFill(fill_type="solid", fgColor=excel_color("#fff5ba"))
        center_alignment = Alignment(horizontal="center", vertical="center")

        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = Font(bold=True)
            cell.alignment = center_alignment
            cell.border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        for row_idx, staff in enumerate(df.index, start=2):
            name_cell = ws.cell(row=row_idx, column=1)
            name_cell.font = Font(bold=True, color=excel_color(get_staff_color(staff)))
            name_cell.alignment = center_alignment
            name_cell.border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

            for col_idx, value in enumerate(df.loc[staff], start=2):
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.alignment = center_alignment
                cell.border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

                if str(value) == "식사":
                    cell.fill = meal_fill
                    continue
                if str(value) == "도슨트":
                    cell.fill = PatternFill(fill_type="solid", fgColor=excel_color("#fde68a"))
                    continue

                zone_color = get_zone_background(value)
                if zone_color:
                    cell.fill = PatternFill(fill_type="solid", fgColor=excel_color(zone_color))

        ws.freeze_panes = "B2"
        ws.column_dimensions["A"].width = 18

        for col_idx in range(2, len(df.columns) + 2):
            column_letter = ws.cell(row=1, column=col_idx).column_letter
            ws.column_dimensions[column_letter].width = 12

    with BytesIO() as buf:
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            edited_df.to_excel(writer, index=True, sheet_name="rotation")
            style_rotation_worksheet(writer.book["rotation"], edited_df)
        buf.seek(0)
        excel_bytes = buf.getvalue()

    def build_table(df):
        table_html = "<div class='table-scroll'><table class='rotation-table'>"
        table_html += "<thead><tr><th>직원</th>"
        for time in df.columns:
            table_html += f"<th>{escape(str(time))}</th>"
        table_html += "</tr></thead><tbody>"
        for staff, row in df.iterrows():
            color = get_staff_color(staff)
            table_html += f"<tr><td class='staff-name' style='color: {color};'>{escape(str(staff))}</td>"
            for _, val in row.items():
                text = normalize_schedule_value(val)
                bg = ""
                if text == "식사":
                    bg = "background-color: #fff5ba;"
                elif is_docent_assignment(text):
                    bg = "background-color: #fde68a;"
                else:
                    zone_color = get_zone_background(text)
                    if zone_color:
                        bg = f"background-color: {zone_color};"
                table_html += f"<td style='{bg}'>{escape(text)}</td>"
            table_html += "</tr>"
        table_html += "</tbody></table></div>"
        return table_html

    def build_zone_coverage_table(coverage_rows, time_slots):
        table_html = "<div class='table-scroll coverage-scroll'><table class='rotation-table coverage-table'>"
        table_html += "<thead><tr><th>구역</th>"
        for slot in time_slots:
            table_html += f"<th>{escape(str(slot))}</th>"
        table_html += "</tr></thead><tbody>"

        for row in coverage_rows:
            table_html += f"<tr><td class='staff-name zone-name'>{escape(str(row['zone']))}</td>"
            for slot in time_slots:
                cell = row.get(slot)
                if cell is None:
                    table_html += "<td class='coverage-cell inactive'>-</td>"
                    continue

                classes = ["coverage-cell"]
                if cell["is_empty"]:
                    classes.append("empty")
                elif cell["remaining_to"] > 0:
                    classes.append("partial")
                else:
                    classes.append("filled")

                table_html += (
                    f"<td class='{' '.join(classes)}'>"
                    f"<div class='coverage-assigned'>{cell['assigned']}명</div>"
                    f"<div class='coverage-required'>TO {cell['to']}명</div>"
                    "</td>"
                )
            table_html += "</tr>"

        table_html += "</tbody></table></div>"
        return table_html

    table_styles = (
        "<style>"
        ".table-scroll{overflow:auto;background:#fff;border:1px solid #ddd;border-radius:12px;}"
        ".rotation-table{width:max-content;min-width:100%;border-collapse:collapse;font-size:0.95rem;}"
        ".rotation-table th,.rotation-table td{border:1px solid #ddd;padding:8px;text-align:center;vertical-align:middle;white-space:nowrap;}"
        ".rotation-table thead th{position:sticky;top:0;background:#f8f9fa;z-index:3;}"
        ".rotation-table .staff-name{position:sticky;left:0;background:#fff;font-weight:700;z-index:2;}"
        ".rotation-table thead th:first-child{left:0;z-index:4;}"
        ".coverage-scroll{margin:12px 0 20px;}"
        ".coverage-table .zone-name{font-weight:700;color:#111827;}"
        ".coverage-cell{min-width:88px;background:#ffffff;}"
        ".coverage-cell.inactive{background:#f8fafc;color:#94a3b8;}"
        ".coverage-cell.filled{background:#f0fdf4;}"
        ".coverage-cell.partial{border:2px solid #eab308 !important;background:#fef9c3;}"
        ".coverage-cell.empty{border:2px solid #dc2626 !important;background:#fff1f2;}"
        ".coverage-assigned{font-size:0.95rem;font-weight:700;color:#111827;}"
        ".coverage-required{margin-top:4px;font-size:0.78rem;color:#64748b;}"
        "</style>"
    )
    coverage_rows, total_empty_zones, total_remaining_to, affected_times = build_zone_coverage_summary(edited_df)
    table_html = build_table(edited_df)
    coverage_table_html = build_zone_coverage_table(coverage_rows, edited_df.columns)
    page_html = "<!doctype html><html lang='ko'><head><meta charset='utf-8'/><title>모바일 공유 현황판</title>"
    page_html += (
        "<style>"
        "html,body{height:100%;margin:0;padding:0;background:#f8fafc;font-family:'Pretendard','Noto Sans KR',sans-serif;}"
        ".page-wrap{display:flex;flex-direction:column;height:100%;padding:16px;box-sizing:border-box;gap:12px;}"
        "h1{margin:0;font-size:1.4rem;}"
        "</style>"
        f"{table_styles}"
    )
    page_html += "</head><body><div class='page-wrap'><h1>모바일 공유 현황판</h1>"
    page_html += table_html
    page_html += "</div></body></html>"

    widget_html = f"""
    <div style='margin-bottom:8px;'>
        <button style='border:0; padding:10px 16px; font-weight:600; background:#111827; color:#fff; border-radius:8px; cursor:pointer;'
                onclick='openLargeRotation()'>🖥️ 크게 보기</button>
    </div>
    <script>
    const largeRotationContent = {json.dumps(page_html)};
    function openLargeRotation() {{
        const win = window.open('', '_blank');
        if (!win) return;
        win.document.write(largeRotationContent);
        win.document.close();
    }}
    </script>
    """
    st.markdown(table_styles, unsafe_allow_html=True)
    st.markdown("### 🎨 컬러 현황표")
    st.caption("위 수정 화면의 변경 내용이 바로 반영되는 전체 미리보기입니다.")
    st.markdown(table_html, unsafe_allow_html=True)
    st.write("---")
    st.markdown("### 🚨 구역별 배치 인원 체크")
    metric_col1, metric_col2, metric_col3 = st.columns(3)
    metric_col1.metric("빈 구역 총수", total_empty_zones)
    metric_col2.metric("남은 TO 총수", total_remaining_to)
    metric_col3.metric("영향 시간대", affected_times)
    st.caption("TO는 최대 배치 가능 인원입니다. `0명`은 빨간색, TO가 다 차지 않은 칸은 노란색으로 강조합니다.")
    st.markdown(coverage_table_html, unsafe_allow_html=True)
    st.write("---")
    st.markdown("### 📸 모바일 공유용 현황판")
    components.html(widget_html, height=110)
    st.write("---")
    st.markdown("### 📥 다운로드")
    st.download_button("📥 현재 배정 다운로드 (CSV)", data=csv_bytes, file_name=f"{file_name}.csv", mime="text/csv")
    st.download_button(
        "📥 현재 배정 다운로드 (Excel)",
        data=excel_bytes,
        file_name=f"{file_name}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
