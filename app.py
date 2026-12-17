import streamlit as st
import pandas as pd
import folium
from folium import plugins
from streamlit_folium import st_folium
from geopy.geocoders import Nominatim
from geopy.distance import geodesic
import math
import re
import uuid
import json
import requests
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
from streamlit_gsheets import GSheetsConnection
from branca.element import MacroElement
from jinja2 import Template

# -----------------------------------------------------------------------------
# 1. 페이지 설정 및 전역 변수
# -----------------------------------------------------------------------------
st.set_page_config(page_title="Broadcasting Master v1100", layout="wide")

st.markdown("""<style>
    .main .block-container { padding-left: 1rem !important; padding-right: 1rem !important; }
    [data-testid="stSidebar"] { background-color: #f1f3f5 !important; }
    div.element-container:has(.btn-blue) + div.element-container button { background-color: #1971c2 !important; color: white !important; }
    div.element-container:has(.btn-green) + div.element-container button { background-color: #2f9e44 !important; color: white !important; font-size: 16px !important; }
    div.element-container:has(.btn-red) + div.element-container button { background-color: #e03131 !important; color: white !important; }
    div[role="radiogroup"] { gap: 1rem; margin-bottom: 10px; }
</style>""", unsafe_allow_html=True)

SL_DTV = ['SBS', 'KBS2', 'KBS1', 'EBS', 'MBC']
SL_UHD = ['SBS(U)', 'KBS2(U)', 'KBS1(U)', 'EBS(U)', 'MBC(U)']
SL_DMB = ['DMB(SBS)', 'DMB(KBS)', 'DMB(MBC)']
SL_FM = [
    'KBS 1R', 'KBS 2R', 'KBS 3R', 'KBS 클래식FM', 'KBS 쿨FM', 'KBS 해피FM',
    'MBC 표준FM', 'MBC FM4U',
    'SBS 파워FM', 'SBS 러브FM',
    'S 파워FM', 'S 러브FM',
    'EBS FM',
    'CBS 표준FM', 'CBS 음악FM',
    'FEBC 극동방송', 'BBS 불교방송', 'PBC 평화방송', 'WBS 원음방송',
    'TBN 교통방송', 'TBN eFM',
    '국악방송', '국방FM'
]
SL = SL_DTV + SL_UHD + SL_DMB + SL_FM
CL = ['ID', '지역', '구분', '이름', '출력(W)'] + SL + ['위도', '경도', '주소', '출처', '확인일', '좌표확인']
DB = 'stations.csv'
sd = st.session_state


class CrosshairPopupHider(MacroElement):
    """마커 팝업이 열려 있는 동안 중앙 조준경을 숨기고, 닫으면 다시 보여줍니다."""
    _template = Template("""
    {% macro script(this, kwargs) %}
    (function () {
        var mp = {{ this._parent.get_name() }};
        function setCross(show) {
            var e = document.getElementById('crosshair');
            if (e) { e.style.display = show ? 'block' : 'none'; }
        }
        mp.on('popupopen', function () { setCross(false); });
        mp.on('popupclose', function () { setCross(true); });
    })();
    {% endmacro %}
    """)


class MeasureLine(MacroElement):
    """선택한 시설 ↔ 지도 중앙(조준경/GPS 위치) 거리선. 지도를 움직이면 브라우저에서 바로 갱신."""
    _template = Template("""
    {% macro script(this, kwargs) %}
    (function () {
        var mp = {{ this._parent.get_name() }};
        var st = L.latLng({{ this.lat }}, {{ this.lon }});
        var NAME = {{ this.name_js }};
        var line = L.polyline([st, mp.getCenter()], {color: '#ff2d2d', weight: 3, dashArray: '8,6', interactive: false}).addTo(mp);
        var lbl = L.marker(mp.getCenter(), {interactive: false, keyboard: false,
            icon: L.divIcon({className: '', iconSize: null, iconAnchor: [-16, 58], html: ''})}).addTo(mp);
        function brg(a, b) {
            var r = Math.PI / 180, p1 = a.lat * r, p2 = b.lat * r, dl = (b.lng - a.lng) * r;
            var y = Math.sin(dl) * Math.cos(p2);
            var x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
            return (Math.atan2(y, x) / r + 360) % 360;
        }
        function upd() {
            var c = mp.getCenter();
            line.setLatLngs([st, c]);
            lbl.setLatLng(c);
            var km = (mp.distance(st, c) / 1000).toFixed(2);
            var ant = brg(c, st).toFixed(0);
            var html = "<div style='background:rgba(20,20,20,.82);color:#fff;padding:5px 9px;border-radius:7px;"
                     + "font:600 13px sans-serif;white-space:nowrap;box-shadow:0 1px 4px rgba(0,0,0,.4)'>"
                     + "📏 " + NAME + " ↔ " + km + " km<br><span style='font-weight:500'>안테나 방향 " + ant + "°</span></div>";
            var el = lbl.getElement();
            if (el) { el.innerHTML = html; }
        }
        mp.on('move', upd);
        mp.whenReady(upd);
        setTimeout(upd, 300);
    })();
    {% endmacro %}
    """)

    def __init__(self, lat, lon, name):
        super().__init__()
        self._name = "MeasureLine"
        self.lat, self.lon = float(lat), float(lon)
        self.name_js = json.dumps(str(name), ensure_ascii=False)


def secret(name, default=""):
    """st.secrets 안전 조회 (secrets.toml 이 없어도 에러 안 남)"""
    try:
        return st.secrets.get(name, default)
    except Exception:
        return default


def new_id():
    return uuid.uuid4().hex[:8]


# -----------------------------------------------------------------------------
# 2. 세션 상태 초기화
# -----------------------------------------------------------------------------
if 'init' not in sd:
    sd.update({
        'gs_sync_on': True, 'map_layer': "위성+이름", 'sel_reg': "전체", 'ch_search': "",
        'base_center': [35.1796, 129.0756], 'crosshair_center': [35.1796, 129.0756],
        'base_zoom': 14, 'map_key': 10000, 'm_mode': "신규 등록",
        'target_id': None, 'target_nm': None,
        'in_v_nm': "", 'in_reg_direct': "", 'in_v_cat': "송신소", 'in_v_pwr': "",
        'in_t_la': 35.1796, 'in_t_lo': 129.0756, 'in_v_addr': "",
        'temp_active': False, 'temp_lat': 0.0, 'temp_lon': 0.0,
        'show_crosshair': True, 'show_los_chart': False, 'show_los_line': True, 'map_jump_q': "",
        'pending_update': None,
        'is_admin': (secret("ADMIN_PW") == ""), 'show_measure': False,   # 비밀번호 미설정이면 누구나 편집
        'load_msg': "", 'api_raw': "", 'api_unmatched': [], 'api_multi': [], 'api_jusocode': "", 'in_src': "", 'in_chk_date': "", 'in_coord_chk': "미확인", 'up_key': 0,
    })
    sd['init'] = True

# 앱 업데이트로 새로 생긴 설정값: 이미 열려 있던 세션에도 기본값을 채움
for _k, _v in {'show_measure': False, 'view_center': sd.get('base_center', [35.1796, 129.0756]), 'view_zoom': 14, 'api_multi': [], 'api_jusocode': "", 'api_unmatched': [], 'api_raw': "",
               'in_src': "", 'in_chk_date': "", 'in_coord_chk': "미확인", 'up_key': 0, 'load_msg': "",
               'target_id': None, 'is_admin': (secret("ADMIN_PW") == "")}.items():
    if _k not in sd:
        sd[_k] = _v

for s in SL:
    if f"ch_{s}" not in sd:
        sd[f"ch_{s}"] = ""

if sd.get('pending_update'):
    sel = sd.pending_update
    sd.m_mode = "정보 수정"
    sd.in_v_nm = sel.get('이름', "")
    sd.in_reg_direct = sel.get('지역', "")
    sd.in_v_cat = sel.get('구분', "송신소")
    sd.in_v_pwr = str(sel.get('출력(W)', ""))
    sd.in_v_addr = str(sel.get('주소', ""))
    for s in SL:
        sd[f"ch_{s}"] = str(sel.get(s, "")).strip()
    sd.in_src = str(sel.get('출처', "")).replace("nan", "")
    sd.in_chk_date = str(sel.get('확인일', "")).replace("nan", "")
    _cc = str(sel.get('좌표확인', "")).strip()
    if _cc not in ("미확인", "주소기반", "확인"):      # 기존 데이터(빈 값)는 좌표가 있으면 '확인'으로 간주
        try:
            _has_xy = float(sel.get('위도', 0) or 0) != 0.0
        except Exception:
            _has_xy = False
        _cc = "확인" if _has_xy else "미확인"
    sd.in_coord_chk = _cc
    sd.pending_update = None


# -----------------------------------------------------------------------------
# 3. 핵심 기능 함수
# -----------------------------------------------------------------------------
def safe_float(val, default=0.0):
    try:
        return float(val) if pd.notnull(val) and str(val).strip() != "" else default
    except Exception:
        return default


def calculate_bearing(lat1, lon1, lat2, lon2):
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def parse_coord_input(q):
    """'35.17, 129.07' / '35.17 129.07' / 도분초(35°10'46.5"N 129°4'32"E) 모두 지원"""
    try:
        if '°' in q:
            matches = re.findall(r"(\d+)[°\s]+(\d+)['\s]+([\d\.]+)(?:\"|''|\s)*([NSEW])", q.upper())
            if len(matches) == 2:
                c = []
                for m in matches:
                    dd = float(m[0]) + float(m[1]) / 60 + float(m[2]) / 3600
                    if m[3] in ['S', 'W']:
                        dd *= -1
                    c.append(dd)
                return c[0], c[1]
        nums = re.findall(r"-?\d+\.\d+|-?\d+", q)
        if len(nums) == 2:
            la, lo = float(nums[0]), float(nums[1])
            if -90 <= la <= 90 and -180 <= lo <= 180:
                return la, lo
    except Exception:
        pass
    return None, None


# ---- 3-1. 전파누리/공공데이터 라디오 채널 API (실제 호출) -------------------
def map_to_fm_slot(broadcaster, channel):
    """API가 돌려준 방송사명/채널명을 우리 FM 컬럼명으로 변환. 못 찾으면 None."""
    t = f"{broadcaster} {channel}".upper().replace(" ", "")
    if 'KBS' in t:
        if '클래식' in t: return 'KBS 클래식FM'
        if '쿨' in t: return 'KBS 쿨FM'
        if '해피' in t: return 'KBS 해피FM'
        if '3R' in t or '3라디오' in t: return 'KBS 3R'
        if '2R' in t or '2라디오' in t: return 'KBS 2R'
        if '1R' in t or '1라디오' in t: return 'KBS 1R'
    elif 'MBC' in t:
        if 'FM4U' in t: return 'MBC FM4U'
        if '표준' in t: return 'MBC 표준FM'
    elif 'SBS' in t:
        if '파워' in t: return 'SBS 파워FM'
        if '러브' in t: return 'SBS 러브FM'
    elif any(k in t for k in ['KNN', 'UBC', 'TBC', 'TJB', 'KBC', 'CJB', 'G1', 'OBS', 'LKB']):
        if '파워' in t: return 'S 파워FM'
        if '러브' in t: return 'S 러브FM'
    elif 'EBS' in t: return 'EBS FM'
    elif 'CBS' in t:
        if '음악' in t: return 'CBS 음악FM'
        if '표준' in t: return 'CBS 표준FM'
    elif '극동' in t or 'FEBC' in t: return 'FEBC 극동방송'
    elif '불교' in t or 'BBS' in t: return 'BBS 불교방송'
    elif '평화' in t or 'PBC' in t: return 'PBC 평화방송'
    elif '원음' in t or 'WBS' in t: return 'WBS 원음방송'
    elif '교통' in t or 'TBN' in t:
        return 'TBN eFM' if 'EFM' in t else 'TBN 교통방송'
    elif '국악' in t: return '국악방송'
    elif '국방' in t: return '국방FM'
    return None


def fetch_fm_by_location(lat, lon, jusocode=""):
    """
    전파누리 '라디오 채널 정보 API' 호출 (명세서 기준).
      URL      : https://spectrummap.kr/openapi.do
      요청값   : key(인증키), searchId=02(라디오채널), ltd(위도), lou(경도), jusocode(법정동코드)
      응답     : <row> 안에 BROADAREA(지역), BROAD_NM(방송사), SERVICE_NM(채널명), BROD_FREQ(주파수, Hz)
    인증키는 .streamlit/secrets.toml 의 RADIO_API_KEY 에서 읽습니다.
    못 찾은 값은 비워둡니다 (임의의 기본값을 채우지 않습니다).
    """
    key = secret("RADIO_API_KEY")
    if not key:
        return {}, "secrets.toml 에 RADIO_API_KEY 가 설정되지 않았습니다."
    params = {"key": key, "searchId": "02", "ltd": lat, "lou": lon}
    if jusocode.strip():
        params["jusocode"] = jusocode.strip()
    try:
        r = requests.get("https://spectrummap.kr/openapi.do", params=params, timeout=20)
        r.raise_for_status()
        sd.api_raw = r.text[:3000]
        root = ET.fromstring(r.content)
    except Exception as e:
        return {}, f"API 호출 실패: {e}"

    code = (root.findtext(".//ERR_CODE") or "").strip()
    msg = (root.findtext(".//MESSAGE") or "").strip()
    if code and code != "INFO-000":
        hint = " → 법정동코드(10자리)를 함께 입력해 보세요." if code == "ERROR-300" else ""
        return {}, f"API 응답: {code} {msg}{hint}"

    found, unmatched = {}, []
    for row in root.iter("row"):
        brd = (row.findtext("BROAD_NM") or "").strip()
        chn = (row.findtext("SERVICE_NM") or "").strip()
        area = (row.findtext("BROADAREA") or "").strip()
        f_mhz = safe_float(row.findtext("BROD_FREQ")) / 1_000_000.0   # Hz -> MHz
        if not (87.5 <= f_mhz <= 108.0):        # AM 등 FM 대역 밖 제외
            continue
        slot = map_to_fm_slot(brd, chn)
        if slot:
            found.setdefault(slot, []).append((f"{f_mhz:.1f}", area))
        else:
            unmatched.append(f"{brd} {chn} {f_mhz:.1f}")

    result, multi = {}, []
    for slot, lst in found.items():
        result[slot] = lst[0][0]
        if len({f for f, _ in lst}) > 1:
            multi.append(f"{slot}: " + ", ".join(f"{f}({a})" for f, a in lst))
    sd.api_unmatched = unmatched
    sd.api_multi = multi
    if not result:
        return {}, "응답에 FM 주파수가 없습니다. 아래 '원본 응답'을 확인하세요."
    return result, ""


# ---- 3-1b. 주소 -> 좌표 (카카오 로컬 API) ---------------------------------
def _clean_addr(a):
    a = re.sub(r"\(.*?\)", " ", str(a))
    a = re.sub(r"\s+", " ", a).strip()
    # '산213-8 용마산', '65-1 양산타워' 처럼 번지 뒤 설명어 제거
    m = re.match(r"^(.*?\d+(?:-\d+)?(?:번지)?)\b", a)
    return m.group(1).replace("번지", "") if m else a


def _kakao_get(path, params):
    key = secret("KAKAO_REST_KEY")
    r = requests.get(f"https://dapi.kakao.com/v2/local/search/{path}.json",
                     headers={"Authorization": f"KakaoAK {key}"}, params=params, timeout=10)
    if r.status_code in (401, 403):
        raise PermissionError(f"카카오 인증 오류({r.status_code}): 키 또는 '카카오맵 사용 설정'을 확인하세요.")
    if r.status_code == 400:
        raise PermissionError(f"카카오 요청 거부(400): 무료 쿼터 초과일 수 있습니다. {r.text[:120]}")
    r.raise_for_status()
    return r.json().get("documents", [])


def kakao_geocode(addr, name=""):
    """
    1) 주소 검색 (원문 → 설명어 제거)
    2) 실패하면 키워드 검색: '시설명 중계소/송신소', 주소 끝의 산 이름(예: 미륵산, 망해봉)
       — 결과의 주소가 같은 시·군·구일 때만 채택
    반환: (위도, 경도, 설명) / 실패 시 (None, None, 사유)
    """
    if not secret("KAKAO_REST_KEY"):
        return None, None, "secrets 에 KAKAO_REST_KEY 가 없습니다."
    addr = str(addr).strip()
    tried = []
    try:
        for q in dict.fromkeys([addr, _clean_addr(addr)]):
            if not q:
                continue
            tried.append(q)
            docs = _kakao_get("address", {"query": q, "size": 1})
            if docs:
                return float(docs[0]["y"]), float(docs[0]["x"]), "주소"
        toks = addr.split()
        area = next((t for t in toks[1:] if re.search(r"(시|군|구)$", t)), "")
        nm = re.sub(r"\(.*?\)", "", str(name)).strip()
        kws = [f"{area} {nm} 중계소", f"{area} {nm} 송신소"] if nm else []
        tail = [t for t in toks if re.search(r"(산|봉|타워)$", t) and not re.search(r"\d", t)]
        kws += [f"{area} {t}" for t in tail]
        for q in dict.fromkeys(k.strip() for k in kws if k.strip()):
            tried.append(q)
            for d in _kakao_get("keyword", {"query": q, "size": 5}):
                if area and area not in (d.get("address_name", "") + d.get("road_address_name", "")):
                    continue
                return float(d["y"]), float(d["x"]), f"키워드({d.get('place_name', '')})"
    except PermissionError as e:
        return None, None, str(e)
    except Exception as e:
        return None, None, f"호출 실패: {e}"
    return None, None, "찾지 못함: " + " / ".join(tried)


# ---- 3-2. 지형 기반 가시선(LOS) 분석 ---------------------------------------
@st.cache_data(ttl=86400, show_spinner=False)
def get_elevations(lats, lons):
    r = requests.get(
        "https://api.open-meteo.com/v1/elevation",
        params={"latitude": ",".join(f"{x:.6f}" for x in lats),
                "longitude": ",".join(f"{x:.6f}" for x in lons)},
        timeout=15)
    r.raise_for_status()
    return r.json()["elevation"]


def terrain_los(la1, lo1, la2, lo2, h_tx, h_rx, f_mhz, n=50):
    D = geodesic((la1, lo1), (la2, lo2)).km
    lats = tuple(la1 + (la2 - la1) * i / (n - 1) for i in range(n))
    lons = tuple(lo1 + (lo2 - lo1) * i / (n - 1) for i in range(n))
    elev = get_elevations(lats, lons)
    f_ghz = f_mhz / 1000.0
    rows = []
    tx_top, rx_top = elev[0] + h_tx, elev[-1] + h_rx
    for i in range(n):
        d1 = D * i / (n - 1)
        d2 = D - d1
        bulge = d1 * d2 / 17.0                        # 등가지구반경계수 K=4/3
        obstacle = elev[i] + bulge
        los = tx_top + (rx_top - tx_top) * d1 / D
        f1 = 17.32 * math.sqrt(d1 * d2 / (f_ghz * D)) if D > 0 else 0
        rows.append({"거리(km)": round(d1, 3), "지형+곡률(m)": obstacle,
                     "LOS 직선(m)": los, "LOS-0.6F1(m)": los - 0.6 * f1,
                     "여유(m)": los - obstacle, "0.6F1(m)": 0.6 * f1})
    return D, pd.DataFrame(rows)


# ---- 3-3. 가까운 송신소 추천 ----------------------------------------------
def nearest_stations(df, lat, lon, n=5):
    d = df.copy()
    d['lat_f'] = d['위도'].apply(safe_float)
    d['lon_f'] = d['경도'].apply(safe_float)
    d = d[d['lat_f'] != 0.0]
    if d.empty:
        return d
    d['거리(km)'] = d.apply(lambda r: geodesic((lat, lon), (r['lat_f'], r['lon_f'])).km, axis=1)
    d['안테나 방향(°)'] = d.apply(lambda r: calculate_bearing(lat, lon, r['lat_f'], r['lon_f']), axis=1)
    cols = ['이름', '구분', '거리(km)', '안테나 방향(°)'] + SL_DTV + SL_UHD
    return d.sort_values('거리(km)').head(n)[cols]


def generate_popup_html(r):
    def fmt(v, is_fm):
        vs = str(v).strip()
        if not vs or vs == 'nan':
            return ""
        if is_fm:
            try: return f"{float(vs):.1f}"
            except Exception: return vs
        try: return str(int(float(vs)))
        except Exception: return vs

    dtv_h = "".join([f"<div style='display:flex; justify-content:space-between; margin-bottom:3px;'><span><b>{s}</b></span><span>{fmt(r.get(s, ''), False)}</span></div>" for s in SL_DTV if fmt(r.get(s, ''), False)])
    uhd_h = "".join([f"<div style='display:flex; justify-content:space-between; color:#007bff; margin-bottom:3px;'><span><b>{s}</b></span><span>{fmt(r.get(s, ''), False)}</span></div>" for s in SL_UHD if fmt(r.get(s, ''), False)])
    dmb_h = "".join([f"<div style='display:flex; justify-content:space-between; margin-bottom:3px; border-bottom:1px solid #eee; padding-bottom:2px;'><span><b>{s}</b></span><span style='color:#087f5b;'>{fmt(r.get(s, ''), False)}</span></div>" for s in SL_DMB if fmt(r.get(s, ''), False)])
    fm_items = [f"<div style='display:flex; justify-content:space-between; width:48%; margin-bottom:3px;'><span><b style='font-size:12px;'>{s}</b></span><span style='color:#d6336c; font-weight:bold;'>{fmt(r.get(s, ''), True)}</span></div>" for s in SL_FM if fmt(r.get(s, ''), True)]
    fm_h = "<div style='display:flex; flex-wrap:wrap; justify-content:space-between;'>" + "".join(fm_items) + "</div>"
    pwr_h = f"<br><span style='color:#e67700;'><b>⚡ 출력:</b> {r.get('출력(W)', '')}</span>" if str(r.get('출력(W)', '')).strip() else ""

    html = f"""<div style='width:360px; font-family:sans-serif; font-size:14px; max-height:450px; overflow-y:auto; overflow-x:hidden;'>
        <div style='font-size:16px; font-weight:bold;'>[{r.get('구분','')}] {r.get('이름','')}</div>
        <div style='color:#555;'>{r.get('주소','')}{pwr_h}</div>
        <hr style='margin: 8px 0;'>
    """
    if dtv_h or uhd_h:
        html += f"""<details open style="margin-bottom: 5px;"><summary style="cursor: pointer; background: #f1f3f5; padding: 6px; font-weight: bold; border-radius: 4px; border: 1px solid #dee2e6;">📺 DTV & UHD 채널</summary>
            <div style='display:flex; justify-content:space-between; padding:8px 5px;'><div style='width:48%;'>{dtv_h}</div><div style='width:48%; border-left:1px solid #ddd; padding-left:10px;'>{uhd_h}</div></div></details>"""
    if dmb_h:
        html += f"""<details style="margin-bottom: 5px;"><summary style="cursor: pointer; background: #ebfbee; padding: 6px; font-weight: bold; border-radius: 4px; border: 1px solid #b2f2bb;">📱 DMB 대역</summary>
            <div style='padding:8px 5px;'>{dmb_h}</div></details>"""
    if fm_items:
        html += f"""<details style="margin-bottom: 5px;"><summary style="cursor: pointer; background: #fff0f6; padding: 6px; font-weight: bold; border-radius: 4px; border: 1px solid #ffdeeb;">📻 FM 라디오 주파수</summary>
            <div style='padding:8px 5px;'>{fm_h}</div></details>"""
    foot = []
    _c = str(r.get('좌표확인', '')).strip()
    if _c == '미확인':
        foot.append("⚠️ 좌표 미확인")
    elif _c == '주소기반':
        foot.append("📍 주소 기준 근사 위치(철탑 위치 확인 필요)")
    if str(r.get('출처', '')).strip() not in ('', 'nan'):
        foot.append(f"출처: {r.get('출처')}")
    if str(r.get('확인일', '')).strip() not in ('', 'nan'):
        foot.append(f"확인일: {r.get('확인일')}")
    if foot:
        html += "<div style='font-size:11px;color:#868e96;margin-top:6px;border-top:1px solid #eee;padding-top:4px;'>" + " · ".join(foot) + "</div>"
    html += "</div>"
    return html


# ---- 3-3b. 일괄 업로드: 헤더 인식 / 이름 정규화 / 병합 ----------------------
UP_FIELDS = ['구분', '출력(W)'] + SL + ['위도', '경도', '주소']
HDR_LOOKUP = {re.sub(r"[\s_]", "", c).upper(): c for c in CL if c != 'ID'}
HDR_LOOKUP.update({
    'KBS1TV': 'KBS1', 'KBS2TV': 'KBS2', 'EBSTV': 'EBS', 'MBCTV': 'MBC', 'SBSTV': 'SBS',
    'KBSUHD1TV': 'KBS1(U)', 'KBSUHD2TV': 'KBS2(U)', 'KBSUHD1': 'KBS1(U)', 'KBSUHD2': 'KBS2(U)',
    '시설명': '이름', '송/중계소': '이름', '송중계소': '이름', '중계소명': '이름', '지역명': '지역',
    '출력': '출력(W)',
})


def norm_name(n, keep_paren=False):
    """같은 장소 판별용 이름 정규화. keep_paren=True 면 '(KNN)' 같은 괄호 표기를 남겨 구별."""
    t = re.sub(r"\(송\)", "", str(n))
    if not keep_paren:
        t = re.sub(r"\(.*?\)", "", t)
    t = re.sub(r"간이중계소|송중계소|중계소|송신소|중계국|DTVR|TVR|UHD|송신", "", t, flags=re.I)
    return re.sub(r"[\s\-_·.]", "", t)


def clean_ch(v):
    v = str(v).strip()
    if v.lower() in ("nan", "none"):
        return ""
    if re.fullmatch(r"\d+\.0", v):
        v = v[:-2]
    return v


def prepare_upload(raw):
    df = raw.copy()
    df.columns = [HDR_LOOKUP.get(re.sub(r"[\s_]", "", str(c)).upper(), str(c).strip()) for c in df.columns]
    df = df.loc[:, ~pd.Index(df.columns).duplicated()]
    for need in ['지역', '이름']:
        if need not in df.columns:
            return None, f"'{need}' 열이 없습니다. 업로드 양식을 확인하세요."
    for c in CL:
        if c not in df.columns:
            df[c] = ""
    df = df[CL].astype(str).apply(lambda col: col.map(clean_ch))
    df = df[(df['지역'] != "") & (df['이름'] != "")].copy()
    raw_name = df['이름']
    infer = raw_name.apply(lambda n: '송신소' if ('(송)' in n or '송신' in n) else '중계소')
    df['구분'] = df['구분'].where(df['구분'] != "", infer)
    df['이름'] = raw_name.str.replace(r"\(송\)", "", regex=True).str.strip()
    return df.reset_index(drop=True), ""


def plan_merge(cur, up, overwrite=False, ignore_region=False):
    """
    업로드 행을 기존 데이터에 병합.
    - 같은 지역 + 같은 이름(괄호 표기 포함)이면 병합
    - 괄호만 다른 후보가 여러 개(예: 정관(KBS/MBC), 정관(KNN))이거나,
      다른 지역에 같은 이름이 있으면 자동 병합하지 않고 '보류' 목록으로 돌려줌 (잘못 섞이는 것 방지)
    반환: (병합결과, 신규수, 병합수, 충돌표, 보류표)
    """
    cur = cur.copy().reset_index(drop=True)
    pre = lambda reg: "" if ignore_region else str(reg).strip() + "|"
    strict, loose, byname = {}, {}, {}

    def has_q(nm):      # '정관(KNN)'처럼 괄호로 구별한 이름인가 ('(송)' 제외)
        return "(" in re.sub(r"\(송\)", "", str(nm))

    def register(i):
        reg, nm = cur.at[i, '지역'], cur.at[i, '이름']
        strict.setdefault(pre(reg) + norm_name(nm, True), []).append(i)
        loose.setdefault(pre(reg) + norm_name(nm, False), []).append(i)
        byname.setdefault(norm_name(nm, False), []).append(i)

    for i in range(len(cur)):
        register(i)

    n_new = n_merge = 0
    conflicts, held = [], []
    for _, r in up.iterrows():
        sk, lk = pre(r['지역']) + norm_name(r['이름'], True), pre(r['지역']) + norm_name(r['이름'], False)
        i = None
        cand = strict.get(sk, [])
        if len(cand) == 1:
            i = cand[0]
        elif len(cand) > 1:
            held.append({'지역': r['지역'], '이름': r['이름'], '사유': '이름이 같은 기존 행이 여러 개'})
            continue
        else:
            cand = loose.get(lk, [])
            if has_q(r['이름']):   # 괄호로 구별된 이름은 괄호 표기가 다른 행과 합치지 않음
                cand = [j for j in cand if not has_q(cur.at[j, '이름'])]
            if len(cand) == 1:
                i = cand[0]
            elif len(cand) > 1:
                names = ", ".join(str(cur.at[j, '이름']) for j in cand)
                held.append({'지역': r['지역'], '이름': r['이름'], '사유': f'비슷한 기존 행이 여러 개: {names}'})
                continue
            elif not ignore_region and not has_q(r['이름']):
                others = byname.get(norm_name(r['이름'], False), [])
                if others:
                    where = ", ".join(f"{cur.at[j, '지역']} {cur.at[j, '이름']}" for j in others)
                    held.append({'지역': r['지역'], '이름': r['이름'], '사유': f'다른 지역에 같은 이름이 있음: {where}'})
                    continue

        if i is not None:
            n_merge += 1
            for c in UP_FIELDS:
                nv = r[c]
                if nv == "":
                    continue
                ov = str(cur.at[i, c]).strip()
                if ov in ("", "nan") or ov == nv:
                    cur.at[i, c] = nv
                else:
                    conflicts.append({'지역': cur.at[i, '지역'], '이름': cur.at[i, '이름'], '항목': c,
                                      '기존값': ov, '업로드값': nv, '처리': '덮어씀' if overwrite else '기존값 유지'})
                    if overwrite:
                        cur.at[i, c] = nv
            if r['출처']:
                osrc = str(cur.at[i, '출처']).strip().replace("nan", "")
                if r['출처'] not in osrc:
                    cur.at[i, '출처'] = (osrc + " / " + r['출처']) if osrc else r['출처']
            if r['확인일']:
                cur.at[i, '확인일'] = r['확인일']
        else:
            row = {c: r[c] for c in CL}
            row['ID'] = new_id()
            if not row['좌표확인']:
                row['좌표확인'] = '미확인'
            cur.loc[len(cur)] = [row[c] for c in CL]
            register(len(cur) - 1)
            n_new += 1
    return cur, n_new, n_merge, pd.DataFrame(conflicts), pd.DataFrame(held)


# ---- 3-4. DB 입출력 ------------------------------------------------------
def ensure_ids(df):
    mask = df['ID'].astype(str).str.strip().isin(["", "nan"])
    if mask.any():
        df.loc[mask, 'ID'] = [new_id() for _ in range(int(mask.sum()))]
    return df


def load_db():
    def migrate(df):
        if '커버리지' in df.columns and '출력(W)' not in df.columns:
            df.rename(columns={'커버리지': '출력(W)'}, inplace=True)
        for c in CL:
            if c not in df.columns:
                df[c] = ""
        return ensure_ids(df[CL].copy())

    if sd.gs_sync_on:
        try:
            st.cache_data.clear()
            conn = st.connection("gsheets", type=GSheetsConnection)
            df = conn.read(ttl=0).astype(str).fillna("")
            df.columns = [c.strip() for c in df.columns]
            sd.load_msg = ""
            return migrate(df)
        except Exception as e:
            sd.load_msg = f"구글시트 읽기 실패 → 로컬 CSV 사용 중: {e}"
    try:
        df = pd.read_csv(DB, dtype=str, encoding='utf-8-sig').fillna("")
        return migrate(df)
    except Exception:
        return pd.DataFrame(columns=CL, dtype=str)


def save_db(df):
    """(성공여부, 메시지) 반환. 실패를 숨기지 않습니다."""
    df[CL].to_csv(DB, index=False, encoding='utf-8-sig')
    if not sd.gs_sync_on:
        return True, "로컬 CSV에만 저장되었습니다 (클라우드 연동 꺼짐)."
    try:
        conn = st.connection("gsheets", type=GSheetsConnection)
        conn.update(data=df[CL])
        return True, "구글시트와 로컬 CSV에 저장되었습니다."
    except Exception as e:
        return False, f"⚠️ 구글시트 저장 실패 (로컬 CSV에만 저장됨): {e}"


def get_filtered_sorted_df(df, sel_reg, q):
    res = df if sel_reg == "전체" else df[df['지역'] == sel_reg]
    if q:
        target = res['이름'] + " " + res['지역'] + " " + res['주소']
        res = res[target.str.contains(q, case=False, na=False, regex=False)]
    if not res.empty:
        res = res.copy()
        res['구분_순서'] = res['구분'].map({'송신소': 1, '중계소': 2}).fillna(3)
        res = res.sort_values(by=['지역', '구분_순서', '이름']).drop(columns=['구분_순서']).reset_index(drop=True)
    return res


def valid_inputs():
    errs = []
    if not sd.in_v_nm or not sd.in_reg_direct:
        errs.append("지역명 또는 시설명이 비어있습니다.")
    if not (-90 <= sd.in_t_la <= 90 and -180 <= sd.in_t_lo <= 180):
        errs.append("위도/경도 범위가 올바르지 않습니다.")
    for s in SL_FM:
        v = str(sd.get(f"ch_{s}", "")).strip()
        if v and not (87.5 <= safe_float(v, -1) <= 108.0):
            errs.append(f"{s}: FM 주파수는 87.5~108.0 MHz 이어야 합니다 (입력값 {v}).")
    for s in SL_DTV + SL_UHD:
        v = str(sd.get(f"ch_{s}", "")).strip()
        if v and not (14 <= safe_float(v, -1) <= 69):
            errs.append(f"{s}: 물리채널은 14~69 이어야 합니다 (입력값 {v}).")
    dup = sd.df[(sd.df['이름'] == sd.in_v_nm) & (sd.df['지역'] == sd.in_reg_direct)]
    if sd.m_mode == "신규 등록" and not dup.empty:
        errs.append("같은 지역에 동일한 시설명이 이미 있습니다.")
    return errs


if 'df' not in sd:
    sd.df = load_db()


# -----------------------------------------------------------------------------
# 4. 사이드바
# -----------------------------------------------------------------------------
def render_facility_tab():
    st.markdown('<span class="btn-blue"></span>', unsafe_allow_html=True)
    if st.button("🎯 1. 조준경 위치 추출 (신규/수정)", use_container_width=True):
        sd.in_t_la, sd.in_t_lo = sd.crosshair_center
        sd.base_center = [sd.in_t_la, sd.in_t_lo]
        sd.view_center = [sd.in_t_la, sd.in_t_lo]
        sd.view_zoom = 16
        sd.just_jumped = True
        try:
            loc = Nominatim(user_agent="b_master", timeout=5).reverse(f"{sd.in_t_la}, {sd.in_t_lo}")
            if loc:
                sd.in_v_addr = loc.address
        except Exception:
            st.toast("주소 자동조회 실패 - 주소를 직접 입력하세요.", icon="⚠️")
        sd.temp_active = True
        sd.temp_lat, sd.temp_lon = sd.crosshair_center
        sd.in_coord_chk = "확인"
        st.toast("📍 조준경 위치가 추출되었습니다!", icon="✅")
        st.rerun()

    if st.button("🔄 2. 입력창 초기화", use_container_width=True):
        sd.m_mode = "신규 등록"
        sd.target_id = None
        sd.target_nm = None
        sd.in_v_nm = ""
        sd.in_reg_direct = ""
        sd.in_v_pwr = ""
        sd.in_src = ""
        sd.in_chk_date = ""
        sd.in_coord_chk = "미확인"
        sd.temp_active = False
        sd.show_los_chart = False
        for s in SL:
            sd[f"ch_{s}"] = ""
        st.rerun()

    if sd.in_t_la != 0.0 and sd.in_t_lo != 0.0:
        st.markdown(f"**📋 위치 정보 복사** ({sd.target_nm if sd.target_nm else '신규 위치'})")
        c1, c2 = st.columns(2)
        with c1:
            st.caption("📍 좌표 (위도, 경도)")
            st.code(f"{sd.in_t_la}, {sd.in_t_lo}", language="text")
        with c2:
            st.caption("🏠 주소")
            st.code(sd.get("in_v_addr", "") or "주소 정보 없음", language="text")

    st.markdown("<hr style='margin: 10px 0;'>", unsafe_allow_html=True)
    st.radio("작업 모드 선택", ["신규 등록", "정보 수정", "데이터 삭제"], key="m_mode", horizontal=True)

    if sd.m_mode == "데이터 삭제":
        st.error(f"'{sd.target_nm}' 시설을 영구 삭제합니다.")
        st.markdown('<span class="btn-red"></span>', unsafe_allow_html=True)
        if st.button("🚨 삭제 실행", use_container_width=True) and sd.target_id:
            sd.df = load_db()                                # 동료 수정분 보호: 저장 직전 최신본 재로드
            sd.df = sd.df[sd.df['ID'] != sd.target_id]      # 이름이 아닌 ID로 삭제
            ok, msg = save_db(sd.df)
            sd.target_id = None
            sd.target_nm = None
            (st.success if ok else st.error)(msg)
            st.rerun()

    st.text_input("지역 (장부 분류용)", key="in_reg_direct")

    with st.expander("📻 라디오 주파수 자동 조회 (전파누리/공공데이터 API)", expanded=False):
        st.caption("1번 버튼으로 뽑은 조준경 좌표 기준으로 조회합니다. 결과는 반드시 눈으로 검증 후 저장하세요.")
        st.text_input("법정동코드 (선택, 10자리)", key="api_jusocode",
                      placeholder="예: 2647010100  (오류가 나면 입력)")
        if st.button("⚡ 현재 좌표로 FM 주파수 조회", use_container_width=True):
            with st.spinner("조회 중..."):
                rf, err = fetch_fm_by_location(sd.in_t_la, sd.in_t_lo, sd.get("api_jusocode", ""))
            if rf:
                for k, v in rf.items():
                    sd[f"ch_{k}"] = v
                st.success(f"{len(rf)}개 채널 주파수를 불러왔습니다. 값을 확인하세요.")
                if sd.get("api_multi"):
                    st.warning("같은 방송이 여러 주파수로 조회됨 (첫 번째 값 입력, 직접 확인 필요): " + " / ".join(sd.api_multi))
                if sd.api_unmatched:
                    st.warning("컬럼에 매칭되지 않은 방송: " + ", ".join(sd.api_unmatched))
                st.rerun()
            else:
                st.error(err)
        if sd.api_raw:
            with st.expander("원본 응답 (디버그용)"):
                st.code(sd.api_raw, language="xml")

    st.text_input("시설명", key="in_v_nm")
    c_cat, c_pwr = st.columns(2)
    with c_cat: st.radio("구분", ["송신소", "중계소"], key="in_v_cat", horizontal=True)
    with c_pwr: st.text_input("출력 (예: 2.5KW, 20W)", key="in_v_pwr")
    st.text_area("주소 입력 (수동 편집 가능)", key="in_v_addr", height=70)
    c_s1, c_s2, c_s3 = st.columns([2, 1, 1])
    with c_s1: st.text_input("출처 (방송사 페이지 등)", key="in_src")
    with c_s2: st.text_input("확인일", key="in_chk_date", placeholder="2026-11-30")
    with c_s3: st.selectbox("좌표", ["미확인", "주소기반", "확인"], key="in_coord_chk")

    with st.expander("📺 DTV & UHD 채널 입력"):
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**DTV**")
            for s in SL_DTV: st.text_input(s, key=f"ch_{s}")
        with c2:
            st.markdown("**UHD**")
            for s in SL_UHD: st.text_input(s, key=f"ch_{s}")

    with st.expander("📻 DMB & 확장 FM 채널 입력", expanded=True):
        st.markdown("**DMB**")
        cols = st.columns(3)
        for col, s in zip(cols, SL_DMB):
            with col: st.text_input(s, key=f"ch_{s}")
        st.markdown(f"**FM 라디오 (총 {len(SL_FM)}개 채널)**")
        c_fm1, c_fm2 = st.columns(2)
        for i, s in enumerate(SL_FM):
            with c_fm1 if i % 2 == 0 else c_fm2:
                st.text_input(s, key=f"ch_{s}")

    st.markdown('<span class="btn-green"></span>', unsafe_allow_html=True)
    if st.button("✅ 3. 데이터 통합 저장", use_container_width=True):
        errs = valid_inputs()
        if errs:
            for e in errs: st.error(e)
        else:
            is_edit = (sd.m_mode == "정보 수정" and sd.target_id)
            rid = sd.target_id if is_edit else new_id()
            v = [rid, sd.in_reg_direct, sd.in_v_cat, sd.in_v_nm, sd.in_v_pwr] \
                + [sd[f"ch_{s}"] for s in SL] + [str(sd.in_t_la), str(sd.in_t_lo), sd.in_v_addr, sd.in_src, sd.in_chk_date, sd.in_coord_chk]
            sd.df = load_db()                                # 동료 수정분 보호: 저장 직전 최신본 재로드
            if is_edit and (sd.df['ID'] == rid).any():
                sd.df.loc[sd.df['ID'] == rid, CL] = v
            else:
                sd.df = pd.concat([sd.df, pd.DataFrame([v], columns=CL)], ignore_index=True)
            ok, msg = save_db(sd.df)
            sd.target_id, sd.target_nm = rid, sd.in_v_nm
            sd.temp_active = False
            (st.success if ok else st.error)(msg)
            if ok:
                st.rerun()


def render_geocode():
    with st.expander("📍 주소 → 좌표 일괄 변환 (카카오)", expanded=False):
        if not sd.is_admin:
            st.info("편집 비밀번호를 입력하면 사용할 수 있습니다.")
            return
        if not secret("KAKAO_REST_KEY"):
            st.warning("secrets 에 KAKAO_REST_KEY 를 넣어야 사용할 수 있습니다.")
            return
        df = sd.df
        redo = st.checkbox("좌표가 있어도 '미확인'인 시설은 주소 좌표로 다시 계산 (예전 시트 좌표 교체)", value=False,
                           help="예전 시트에서 가져온 근사 좌표를 카카오 주소 좌표로 바꿉니다. 직접 조준경으로 찍은 좌표가 '미확인'으로 남아 있다면 체크하지 마세요.")
        has_addr = (df['주소'].str.strip() != "") & ~df['주소'].str.contains("방면|미확인", na=False)
        target = (df['위도'].apply(safe_float) == 0.0)
        if redo:
            target = target | (df['좌표확인'].astype(str).str.strip().isin(["미확인", ""]))
        no_xy = df[has_addr & target]
        st.caption("기본: 좌표가 비어 있고 주소가 있는 시설만 변환합니다. 결과는 '주소기반'으로 표시되며, "
                   "필지 중심점이라 실제 철탑과 수백 m 차이 날 수 있습니다.")
        st.markdown(f"**변환 대상: {len(no_xy)}곳**")
        if no_xy.empty:
            return
        st.dataframe(no_xy[['지역', '이름', '주소']], hide_index=True, use_container_width=True, height=200)
        if st.button("🚀 좌표 변환 실행", use_container_width=True):
            found, fails, kw_used = {}, [], []
            bar = st.progress(0.0)
            for k, (_, r) in enumerate(no_xy.iterrows()):
                la, lo, info = kakao_geocode(r['주소'], r['이름'])
                if la is None:
                    fails.append({'지역': r['지역'], '이름': r['이름'], '주소': r['주소'], '사유': info})
                    if "인증" in info or "쿼터" in info or "KAKAO" in info:
                        break
                else:
                    found[r['ID']] = (la, lo)
                    if info != "주소":
                        kw_used.append({'이름': r['이름'], '찾은 방법': info})
                bar.progress((k + 1) / len(no_xy))
            if found:
                fresh = load_db()                                   # 동료 수정분 보호
                for rid, (la, lo) in found.items():
                    m = (fresh['ID'] == rid) & ((fresh['위도'].apply(safe_float) == 0.0) |
                                                 (redo & fresh['좌표확인'].astype(str).str.strip().isin(["미확인", ""])))
                    fresh.loc[m, ['위도', '경도', '좌표확인']] = [f"{la:.7f}", f"{lo:.7f}", "주소기반"]
                ok, msg = save_db(fresh)
                sd.df = fresh
                (st.success if ok else st.error)(f"{len(found)}곳 좌표 입력 완료. {msg}")
            if kw_used:
                st.info(f"{len(kw_used)}곳은 주소 대신 장소 이름으로 찾았습니다. 위치를 특히 확인하세요.")
                st.dataframe(pd.DataFrame(kw_used), hide_index=True, use_container_width=True)
            if fails:
                st.warning(f"{len(fails)}곳 실패 — 주소를 고치거나 조준경으로 직접 입력하세요.")
                st.dataframe(pd.DataFrame(fails), hide_index=True, use_container_width=True)


def render_upload():
    with st.expander("📥 CSV/엑셀 일괄 업로드 (같은 장소 자동 병합)", expanded=False):
        if not sd.is_admin:
            st.info("편집 비밀번호를 입력하면 사용할 수 있습니다.")
            return
        tmpl = pd.DataFrame([{**{c: "" for c in CL if c != 'ID'}, '지역': '부산', '구분': '중계소', '이름': '예시산',
                              'KBS1': '27', '출처': 'KBS 부산 홈페이지', '확인일': '2026-11-30'}])
        st.download_button("📄 업로드 양식 다운로드", tmpl.to_csv(index=False).encode('utf-8-sig'),
                           file_name="upload_template.csv")
        st.caption("열 이름이 'KBS1TV', '송/중계소' 등이어도 자동 인식합니다. 같은 지역에서 이름이 같으면 "
                   "'TVR', '중계소', '(송)' 등을 빼고 비교해 한 행으로 합칩니다.")
        up_file = st.file_uploader("파일 선택 (.csv / .xlsx)", type=["csv", "xlsx"], key=f"up_{sd.up_key}")
        overwrite = st.checkbox("값이 다르면 업로드 값으로 덮어쓰기 (기본: 기존 값 유지)", value=False)
        ignore_region = st.checkbox("지역이 달라도 이름이 같으면 같은 장소로 보기 (예: 부산/경남 양산)", value=False)
        if up_file is None:
            return
        try:
            if up_file.name.lower().endswith(".xlsx"):
                raw = pd.read_excel(up_file, dtype=str)
            else:
                try:
                    raw = pd.read_csv(up_file, dtype=str, encoding='utf-8-sig')
                except UnicodeDecodeError:
                    up_file.seek(0)
                    raw = pd.read_csv(up_file, dtype=str, encoding='cp949')
        except Exception as e:
            st.error(f"파일을 읽지 못했습니다: {e}")
            return
        up, err = prepare_upload(raw)
        if up is None:
            st.error(err)
            return
        merged, n_new, n_merge, conf, held = plan_merge(sd.df, up, overwrite, ignore_region)
        no_xy = int(((up['위도'] == "") | (up['경도'] == "")).sum())
        st.markdown(f"**미리보기:** 신규 {n_new}건 · 기존과 병합 {n_merge}건 · 값 충돌 {len(conf)}건 · 보류 {len(held)}건")
        if len(held):
            st.warning("아래 행은 기존 데이터와 섞일 위험이 있어 **이번에 반영하지 않습니다.** 시트에서 이름/지역을 맞춘 뒤 다시 올리세요.")
            st.dataframe(held, hide_index=True, use_container_width=True)
        if no_xy:
            st.warning(f"{no_xy}건은 좌표가 없어 지도에 표시되지 않습니다 (표에는 나옴). 좌표 확인 후 입력하세요.")
        st.dataframe(up.drop(columns=['ID']), hide_index=True, use_container_width=True)
        if len(conf):
            st.markdown("**값이 다른 항목 (확인 필요)**")
            st.dataframe(conf, hide_index=True, use_container_width=True)
        if st.button("✅ 업로드 반영 (구글시트 저장)", use_container_width=True):
            fresh = load_db()                                  # 동료 수정분 보호
            merged, *_ = plan_merge(fresh, up, overwrite, ignore_region)
            ok, msg = save_db(merged)
            sd.df = merged
            sd.up_key += 1
            st.toast(msg, icon="✅" if ok else "⚠️")
            st.rerun()


with st.sidebar:
    st.header("⚙️ 관제 대시보드")
    sd.gs_sync_on = st.toggle("🌐 클라우드 연동", value=sd.gs_sync_on)
    if sd.load_msg:
        st.warning(sd.load_msg)
    if st.button("🔄 최신 데이터 불러오기 (동료 수정분 반영)", use_container_width=True):
        sd.df = load_db()
        st.rerun()

    # 편집 잠금 (secrets.toml 에 ADMIN_PW 설정 시)
    if not sd.is_admin:
        pw = st.text_input("🔒 편집 비밀번호", type="password")
        if pw and pw == secret("ADMIN_PW"):
            sd.is_admin = True
            st.rerun()
        st.caption("비밀번호 없이는 조회만 가능합니다.")

    new_cross = st.toggle("🎯 화면 중앙 조준경 켜기", value=sd.show_crosshair)
    if new_cross != sd.show_crosshair:
        sd.show_crosshair = new_cross
        sd.map_key += 1
        st.rerun()

    sd.show_measure = st.toggle("📏 선택 시설 ↔ 조준경 거리선", value=sd.show_measure,
                                help="표에서 시설을 클릭하면 그 시설과 지도 중앙(조준경) 사이 거리·안테나 방향을 지도에 표시합니다. "
                                     "지도 왼쪽 위 GPS 버튼을 누르면 내 위치 기준으로 바뀝니다.")

    layers = ["일반", "위성", "위성+이름", "특수지형도"]
    sd.map_layer = st.radio("지도 레이어", layers, index=layers.index(sd.map_layer), horizontal=True)

    st.divider()
    regs = sorted(sd.df['지역'].unique().tolist()) if not sd.df.empty else []
    _opts = ["전체"] + regs
    sd.sel_reg = st.selectbox("🗺️ 지역 필터", _opts,
                              index=_opts.index(sd.sel_reg) if sd.get('sel_reg') in _opts else 0)
    def _clear_search():
        sd["ch_search_box"] = ""
    _c1, _c2 = st.columns([4, 1])
    with _c1:
        sd.ch_search = st.text_input("🔎 내 장부 검색", placeholder="저장된 시설명, 주소 등", key="ch_search_box")
    with _c2:
        st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
        st.button("✖", on_click=_clear_search, help="검색 지우고 전체 목록 보기", use_container_width=True)
    if sd.ch_search:
        st.caption(f"🔎 '{sd.ch_search}' 로 걸러진 목록입니다. ✖ 를 눌러 전체 보기")

    st.markdown("**🌍 원하는 위치로 지도 이동**")
    st.caption("등록된 시설명(예: 황령산), 좌표(위도, 경도), 또는 주소를 입력하세요.")
    with st.form("jump_form", clear_on_submit=False):
        c_jmp, c_btn = st.columns([3, 1])
        with c_jmp:
            jump_q = st.text_input("공간 이동", value=sd.map_jump_q, placeholder="시설명 / 좌표 / 주소 (예: 황령산)", label_visibility="collapsed")
        with c_btn:
            jump_submit = st.form_submit_button("이동", use_container_width=True)
        if jump_submit and jump_q:
            la, lo = parse_coord_input(jump_q)
            hit = None
            if la is None:
                # 1) 내 장부의 시설명으로 먼저 찾기 (예: '이가리', '황령산', '정관')
                q = re.sub(r"\s|송신소|중계소|TVR", "", jump_q)
                d = sd.df[sd.df['위도'].apply(safe_float) != 0.0]
                if q:
                    exact = d[d['이름'].str.replace(r"\(.*?\)|\s", "", regex=True) == q]
                    part = d[d['이름'].str.contains(q, regex=False, na=False)]
                    cand = exact if not exact.empty else part
                    if len(cand) == 1:
                        hit = cand.iloc[0]
                    elif len(cand) > 1:
                        st.toast("같은 이름 여러 곳: " + ", ".join(f"{r['지역']} {r['이름']}" for _, r in cand.head(6).iterrows())
                                 + " — 지역까지 적거나 표에서 클릭하세요.", icon="ℹ️")
                        hit = "multi"
                if hit is not None and not isinstance(hit, str):
                    la, lo = safe_float(hit['위도']), safe_float(hit['경도'])
            if la is None and hit is None:
                try:
                    loc = Nominatim(user_agent="b_master", timeout=5).geocode(jump_q)
                    if loc:
                        la, lo = loc.latitude, loc.longitude
                except Exception:
                    pass
            if la is not None:
                sd.base_center = [la, lo]
                sd.view_center = [la, lo]
                sd.view_zoom = 16
                sd.just_jumped = True
                sd.crosshair_center = [la, lo]
                sd.map_jump_q = jump_q
                if hit is not None and not isinstance(hit, str):
                    # 장부 시설로 이동: 그 시설을 선택 상태로(거리선·LOS·수정 기준)
                    sd.target_id, sd.target_nm = hit['ID'], hit['이름']
                    sd.in_t_la, sd.in_t_lo = la, lo
                    sd.pending_update = hit.to_dict()
                sd.map_key += 1
                st.rerun()
            elif hit != "multi":
                st.toast("검색 실패! 장부 시설명·주소·좌표를 확인하세요.", icon="❌")

    st.divider()
    tab1, tab2 = st.tabs(["📝 시설 관리", "📡 RF 분석"])

    with tab1:
        if sd.is_admin:
            render_facility_tab()
        else:
            st.info("편집 비밀번호를 입력하면 등록/수정/삭제가 가능합니다.")

    # ---------- TAB 2: RF 분석 ----------
    with tab2:
        st.subheader("🧮 물리 채널 ➜ 주파수")
        ch = st.number_input("CH 번호 (14~69)", 14, 69, 14, key="conv_ch")
        f_center = 473 + (ch - 14) * 6
        st.success(f"CH {ch}: {ch and 470 + (ch-14)*6}~{476 + (ch-14)*6} MHz (중심 {f_center} MHz)")
        st.divider()

        st.subheader("📡 가까운 송신소 추천")
        st.caption("지도 중앙 조준경 기준 · 어느 방향으로 안테나를 세울지 보여줍니다.")
        near = nearest_stations(sd.df, *sd.crosshair_center)
        if not near.empty:
            st.dataframe(near.round(1), hide_index=True, use_container_width=True)
            top = near.iloc[0]
            st.info(f"가장 가까운 곳: **{top['이름']}** · {top['거리(km)']:.1f} km · 안테나를 **{top['안테나 방향(°)']:.0f}°** 방향으로")
        else:
            st.caption("좌표가 등록된 시설이 없습니다.")
        st.divider()

        st.subheader("🔍 지형 기반 가시권(LOS) 분석")
        if sd.target_id:
            st.markdown(f"**기준 송신소:** <span style='color:#1864ab; font-weight:bold;'>{sd.target_nm}</span>", unsafe_allow_html=True)
            sd.show_los_chart = st.toggle("🚀 가시선 분석 켜기", value=sd.show_los_chart)
            if sd.show_los_chart:
                h_tx = st.number_input("송신 안테나 높이 (m, 지상고)", 0.0, 500.0, 50.0, step=5.0)
                h_rx = st.number_input("수신 안테나 높이 (m, 지상고)", 0.0, 100.0, 10.0, step=1.0)
                dist_km = geodesic((sd.in_t_la, sd.in_t_lo), sd.crosshair_center).km
                bear = calculate_bearing(sd.in_t_la, sd.in_t_lo, *sd.crosshair_center)
                m1, m2 = st.columns(2)
                m1.metric("수신 거리", f"{dist_km:.2f} km")
                m2.metric("방위각", f"{bear:.1f}°")
                if dist_km > 0.1:
                    try:
                        D, prof = terrain_los(sd.in_t_la, sd.in_t_lo, *sd.crosshair_center, h_tx, h_rx, f_center)
                        st.line_chart(prof.set_index("거리(km)")[["지형+곡률(m)", "LOS 직선(m)", "LOS-0.6F1(m)"]], height=220)
                        mid = prof.iloc[1:-1]
                        worst = mid.loc[mid["여유(m)"].idxmin()]
                        need = worst["0.6F1(m)"]
                        if worst["여유(m)"] < 0:
                            st.error(f"❌ 가시선 차단 가능성: {worst['거리(km)']:.2f}km 지점에서 {-worst['여유(m)']:.0f}m 가림")
                        elif worst["여유(m)"] < need:
                            st.warning(f"⚠️ 프레넬 존 침범: 최소 여유 {worst['여유(m)']:.0f}m (필요 {need:.0f}m, 0.6F1)")
                        else:
                            st.success(f"✅ 가시선 양호: 최소 여유 {worst['여유(m)']:.0f}m (0.6F1 = {need:.0f}m)")
                        st.caption(f"기준 주파수 CH{ch} = {f_center} MHz · K=4/3 · DEM 해상도 약 90m, 건물·수목 미반영 → 참고용 (정밀 분석은 QGIS 권장)")
                        sd.show_los_line = st.checkbox("지도에 빨간색 LOS 라인 그리기", value=sd.show_los_line)
                    except Exception as e:
                        st.error(f"고도 데이터 조회 실패: {e}")
        else:
            st.info("하단 표에서 기준 송신소를 먼저 클릭하세요.")


# -----------------------------------------------------------------------------
# 5. 메인 화면 (folium 지도)
# -----------------------------------------------------------------------------
res_df = get_filtered_sorted_df(sd.df, sd.sel_reg, sd.ch_search)
l_map = {"일반": "m", "위성": "s", "위성+이름": "y"}
if sd.map_layer == "특수지형도":
    tile_url = 'https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png'
    attr = 'Map style: &copy; OpenTopoMap'
    subs = ['a', 'b', 'c']
else:
    # mt0~mt3 서버로 나눠 받아 타일 로딩 속도 개선
    tile_url = f'https://mt{{s}}.google.com/vt/lyrs={l_map[sd.map_layer]}&hl=ko&x={{x}}&y={{y}}&z={{z}}'
    attr = 'Google'
    subs = ['0', '1', '2', '3']

m = folium.Map(location=sd.base_center, zoom_start=sd.base_zoom, tiles=None)
m.get_root().header.add_child(folium.Element("<style>.leaflet-container{background:#e9ecef !important;}</style>"))
folium.TileLayer(tiles=tile_url, attr=attr, subdomains=subs, max_zoom=21, max_native_zoom=18,
                 keepBuffer=6,               # 화면 밖 타일을 더 많이 미리 보관 → 이동 시 흰 영역 감소
                 updateWhenZooming=False,    # 줌 애니메이션 중 불필요한 타일 요청 줄임
                 ).add_to(m)
plugins.LocateControl(position="topleft", drawCircle=False, showPopup=False,
                      strings={"title": "내 위치로 이동 (GPS)"},
                      locateOptions={"enableHighAccuracy": True, "setView": True, "maxZoom": 16}).add_to(m)

crosshair_html = """
<div id="crosshair" style="position: fixed; top: 50%; left: 50%; transform: translate(-50%, -50%); width: 40px; height: 40px; border: 2px solid red; border-radius: 50%; pointer-events: none; z-index: 1000;">
    <div style="position: absolute; top: 50%; left: -10px; width: 60px; height: 2px; background: red;"></div>
    <div style="position: absolute; top: -10px; left: 50%; width: 2px; height: 60px; background: red;"></div>
</div>
"""
if sd.show_crosshair:
    m.get_root().html.add_child(folium.Element(crosshair_html))
    m.add_child(CrosshairPopupHider())

# 마커는 별도 그룹으로 넘겨서, 검색·필터로 마커만 바뀔 때 지도(위성사진)는 다시 그리지 않게 함
fg = folium.FeatureGroup(name="stations")
for _, r in res_df.iterrows():
    lat, lon = safe_float(r['위도']), safe_float(r['경도'])
    if lat == 0.0:
        continue
    folium.Marker([lat, lon], icon=folium.Icon(color='red' if r['구분'] == '송신소' else 'blue'),
                  popup=folium.Popup(generate_popup_html(r), max_width=400)).add_to(fg)

if sd.temp_active:
    folium.Marker([sd.temp_lat, sd.temp_lon], icon=folium.Icon(color='lightgray', icon='info-sign')).add_to(fg)

# 선택 시설 ↔ 조준경 거리선
_want_line = sd.show_measure or (sd.show_los_chart and sd.show_los_line)
if _want_line and sd.get('target_id'):
    _t = sd.df[sd.df['ID'] == sd.target_id]
    if not _t.empty and safe_float(_t.iloc[0]['위도']) != 0.0:
        m.add_child(MeasureLine(safe_float(_t.iloc[0]['위도']), safe_float(_t.iloc[0]['경도']), _t.iloc[0]['이름']))

# center/zoom 은 '일부러 이동할 때'와 '지도 바탕이 새로 만들어질 때'만 바꿔서 넘긴다.
# (지도가 돌려준 값을 매번 되돌려 넣으면 지도가 스스로 확대·축소를 반복하는 문제가 생김)
_sig = (sd.map_layer, sd.show_crosshair, sd.get('target_id') if _want_line else None)
_jumped = sd.pop('just_jumped', False) if 'just_jumped' in sd else False
if not _jumped and sd.get('map_sig') is not None and sd.map_sig != _sig and sd.get('cur_center'):
    sd.view_center = list(sd.cur_center)        # 바탕이 바뀌어도 보던 위치·배율 유지
    sd.view_zoom = int(sd.get('cur_zoom', sd.view_zoom))
sd.map_sig = _sig
try:
    map_res = st_folium(m, use_container_width=True, height=750, key=f"map_{sd.map_key}",
                        center=sd.view_center, zoom=sd.view_zoom, feature_group_to_add=fg,
                        returned_objects=["center", "zoom"])
except TypeError:   # 오래된 streamlit-folium: 마커를 지도에 직접 넣음
    fg.add_to(m)
    map_res = st_folium(m, use_container_width=True, height=750, key=f"map_{sd.map_key}",
                        returned_objects=["center", "zoom"])
if map_res and map_res.get("center"):
    sd.crosshair_center = [map_res["center"]["lat"], map_res["center"]["lng"]]
    sd.cur_center = list(sd.crosshair_center)    # 기억만 하고 지도에 되돌려 넣지 않음
if map_res and map_res.get("zoom"):
    sd.cur_zoom = int(map_res["zoom"])

# -----------------------------------------------------------------------------
# 6. 표 렌더링 및 다운로드
# -----------------------------------------------------------------------------
render_upload()
render_geocode()

st.subheader("📊 전국 방송 시설 데이터 현황")
if not res_df.empty:
    display_df = res_df.drop(columns=['ID']).copy()
    for c in SL_DTV + SL_UHD + SL_DMB:
        display_df[c] = display_df[c].apply(lambda x: str(int(float(x))) if str(x).replace('.', '', 1).isdigit() else x)
    for c in SL_FM:
        display_df[c] = display_df[c].apply(lambda x: f"{float(x):.1f}" if str(x).replace('.', '', 1).isdigit() else x)

    event = st.dataframe(
        display_df.style.apply(lambda row: [f"background-color: {'#fff0f0' if row['구분']=='송신소' else '#f0f7ff'}; color: {'#cc0000' if row['구분']=='송신소' else '#0066cc'};" for _ in row], axis=1),
        use_container_width=True, on_select="rerun", selection_mode="single-row", hide_index=True, key=f"main_table_{sd.sel_reg}_{sd.ch_search}")

    _rows = event.selection.rows if (event and event.selection) else []
    if not _rows:
        sd.last_sel = None          # 선택 해제 → 같은 시설을 다시 눌러도 이동하게
    if _rows:
        idx = _rows[0]
        if idx < len(res_df):
            sel = res_df.iloc[idx]
            # 새로 체크했을 때마다 이동 (이미 선택돼 있던 같은 시설을 다시 눌러도 이동)
            if sd.get('last_sel') != sel['ID']:
                sd.last_sel = sel['ID']
                sd.target_id, sd.target_nm = sel['ID'], sel['이름']
                sd.temp_active = False
                sd.show_los_chart = False
                _la = safe_float(sel.get('위도', 0.0))
                _lo = safe_float(sel.get('경도', 0.0))
                if _la != 0.0 and _lo != 0.0:
                    sd.in_t_la, sd.in_t_lo = _la, _lo
                    sd.base_center = [_la, _lo]
                    sd.view_center = [_la, _lo]
                    sd.view_zoom = 16
                    sd.just_jumped = True
                    sd.crosshair_center = [_la, _lo]
                    sd.map_key += 1
                else:
                    # 좌표가 없는 시설: 지도는 그대로 두고(0,0 아프리카 앞바다로 가지 않게) 안내만
                    sd.in_t_la, sd.in_t_lo = sd.crosshair_center
                    st.toast(f"'{sel['이름']}'은 좌표가 없습니다. 좌표 변환을 실행하거나, 지도에서 철탑에 조준경을 맞추고 "
                             "'조준경 위치 추출' 후 저장하세요.", icon="📍")
                sd.pending_update = sel.to_dict()
                st.rerun()

    if sd.get('target_id'):
        _t = sd.df[sd.df['ID'] == sd.target_id]
        if not _t.empty and safe_float(_t.iloc[0]['위도']) != 0.0:
            if st.button(f"📍 선택한 시설({sd.target_nm})로 지도 다시 이동", use_container_width=True):
                _la, _lo = safe_float(_t.iloc[0]['위도']), safe_float(_t.iloc[0]['경도'])
                sd.base_center = [_la, _lo]
                sd.view_center = [_la, _lo]
                sd.view_zoom = 16
                sd.just_jumped = True
                sd.crosshair_center = [_la, _lo]
                sd.map_key += 1
                st.rerun()

    c1, c2 = st.columns(2)
    with c1:
        st.download_button("📥 CSV 백업 다운로드", data=res_df.to_csv(index=False).encode('utf-8-sig'),
                           file_name="stations_expanded.csv", use_container_width=True)
    with c2:
        kml = ('<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
               + "".join(f"<Placemark><name>{escape(str(r['이름']))}</name><Point><coordinates>{r['경도']},{r['위도']},0</coordinates></Point></Placemark>" for _, r in res_df.iterrows())
               + "</Document></kml>")
        st.download_button("🌍 Google Earth KML 내보내기", data=kml, file_name="stations.kml", use_container_width=True)
