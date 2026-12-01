import base64
import io
import math
import os
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

st.set_page_config(page_title="Учёт гелиевых баллонов (6 приборов)", layout="wide")

st.markdown(
    """
    <style>
        html, body, [class*="css"] {
            font-size: 20px !important;
        }
        h1 {
            font-size: 46px !important;
            font-weight: 700 !important;
        }
        h2, h3, .stSubheader {
            font-size: 32px !important;
            font-weight: 700 !important;
        }
        .stCaption, [data-testid="stCaptionContainer"] {
            font-size: 22px !important;
            line-height: 1.35 !important;
        }
        label, .stTextInput input, .stNumberInput input, .stSelectbox div[data-baseweb="select"] {
            font-size: 22px !important;
        }
        .stButton button, .stDownloadButton button {
            font-size: 22px !important;
            padding: 0.6rem 1.2rem !important;
        }
        [data-testid="stDataFrame"] * {
            font-size: 20px !important;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

DATA_FILE = "helium_log.csv"
COLUMNS = ["№", "Дата", "Прибор", "Пост / Оператор", "№ Баллона", "V_л", "P_нач", "P_тек"]
DEFAULT_DEVICES = [
    "Agilent 6890N (зав. № US10544029)",
    "Trace 1610 (зав. № 724020709)",
    "GC-2010PlusAF (зав. № C11805570951US)",
    "Trace 1310 / ISQ 7000 (зав. № 721000640)",
    "Trace 1610 + AI/AS 1610 (зав. № 725020727)",
    "СЕР-01 / ElvaX Pro (зав. № E112)",
]
DEFAULT_USAGE_INDEX = {
    "Agilent 6890N (зав. № US10544029)": "щоденно",
    "Trace 1610 (зав. № 724020709)": "за наявністю об'єктів",
    "GC-2010PlusAF (зав. № C11805570951US)": "щоденно",
    "Trace 1310 / ISQ 7000 (зав. № 721000640)": "за потреби",
    "Trace 1610 + AI/AS 1610 (зав. № 725020727)": "за потреби",
    "СЕР-01 / ElvaX Pro (зав. № E112)": "не часто",
}
P_MAX = 25.0


def fmt_ua_num(val: float, decimals: int = 2) -> str:
    return f"{val:,.{decimals}f}".replace(",", " ").replace(".", ",")


def estimate_horizon_str(dev_df: pd.DataFrame, rem_l: float) -> str:
    """Авторасчёт ориентировочного срока выдерживания (в месяцах) по темпу расхода."""
    if dev_df.empty or rem_l <= 0:
        return "1 місяць"

    dated = dev_df.copy()
    dated["_dt"] = pd.to_datetime(dated["Дата"], errors="coerce")
    dated = dated.dropna(subset=["_dt"]).sort_values(["_dt", "№"])

    if len(dated) < 2:
        return "1 місяць"

    days_span = (dated["_dt"].iloc[-1] - dated["_dt"].iloc[0]).total_seconds() / 86400.0
    if days_span <= 0:
        return "1 місяць"

    total_cons_l = float(pd.to_numeric(dated["Расход_л"], errors="coerce").fillna(0.0).sum())
    if total_cons_l <= 0:
        return "1 місяць"

    daily_rate_l = total_cons_l / days_span
    monthly_rate_l = daily_rate_l * 30.4375
    if monthly_rate_l <= 0:
        return "1 місяць"

    months = rem_l / monthly_rate_l
    if months < 0.1:
        return "< 0,1 місяця"
    return f"{fmt_ua_num(months, 1)} міс."


def _get_github_cfg():
    try:
        gh = st.secrets.get("github", None)
        if gh and gh.get("token") and gh.get("repo"):
            return {
                "token": str(gh["token"]).strip(),
                "repo": str(gh["repo"]).strip(),
                "branch": str(gh.get("branch", "main")).strip(),
                "path": str(gh.get("path", DATA_FILE)).strip(),
            }
    except Exception:
        pass
    return None


def _gh_headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _gh_contents_url(cfg: dict) -> str:
    return f"https://api.github.com/repos/{cfg['repo']}/contents/{cfg['path']}"


def _gh_get_file(cfg: dict):
    resp = requests.get(
        _gh_contents_url(cfg),
        headers=_gh_headers(cfg["token"]),
        params={"ref": cfg["branch"]},
        timeout=15,
    )
    if resp.status_code == 200:
        data = resp.json()
        raw_b64 = data.get("content", "")
        text = base64.b64decode(raw_b64).decode("utf-8")
        return text, data.get("sha")
    if resp.status_code == 404:
        return None, None
    resp.raise_for_status()
    return None, None


def _gh_put_file(cfg: dict, csv_text: str, message: str, sha: str | None = None):
    payload = {
        "message": message,
        "content": base64.b64encode(csv_text.encode("utf-8")).decode("ascii"),
        "branch": cfg["branch"],
    }
    if sha:
        payload["sha"] = sha

    resp = requests.put(
        _gh_contents_url(cfg),
        headers=_gh_headers(cfg["token"]),
        json=payload,
        timeout=15,
    )
    resp.raise_for_status()


def _normalize_df(df: pd.DataFrame) -> pd.DataFrame:
    for col in COLUMNS:
        if col not in df.columns:
            df[col] = DEFAULT_DEVICES[0] if col == "Прибор" else None
    df = df[COLUMNS].copy()
    if not df.empty:
        df["Дата"] = pd.to_datetime(df["Дата"], errors="coerce").dt.strftime("%Y-%m-%d")
    return df


def init_data() -> pd.DataFrame:
    cfg = _get_github_cfg()
    if cfg:
        try:
            csv_text, sha = _gh_get_file(cfg)
            st.session_state["gh_sha"] = sha
            if csv_text is not None:
                df = pd.read_csv(
                    io.StringIO(csv_text),
                    dtype={"Прибор": str, "№ Баллона": str, "Пост / Оператор": str},
                )
                return _normalize_df(df)

            empty_df = pd.DataFrame(columns=COLUMNS)
            empty_csv = empty_df.to_csv(index=False)
            _gh_put_file(cfg, empty_csv, "Инициализация журнала helium_log.csv", sha=None)
            _, new_sha = _gh_get_file(cfg)
            st.session_state["gh_sha"] = new_sha
            return empty_df
        except Exception as exc:
            st.error(f"Ошибка чтения из GitHub: {exc}")

    if os.path.exists(DATA_FILE):
        df = pd.read_csv(
            DATA_FILE,
            dtype={"Прибор": str, "№ Баллона": str, "Пост / Оператор": str},
        )
        return _normalize_df(df)

    df = pd.DataFrame(columns=COLUMNS)
    df.to_csv(DATA_FILE, index=False)
    return df


def save_data(df: pd.DataFrame, commit_msg: str):
    norm = _normalize_df(df)
    csv_text = norm.to_csv(index=False)
    norm.to_csv(DATA_FILE, index=False)

    cfg = _get_github_cfg()
    if cfg:
        try:
            _, current_sha = _gh_get_file(cfg)
            sha_to_use = current_sha or st.session_state.get("gh_sha")
            _gh_put_file(cfg, csv_text, commit_msg, sha=sha_to_use)
            _, updated_sha = _gh_get_file(cfg)
            st.session_state["gh_sha"] = updated_sha
            st.toast("Сохранено в GitHub", icon="✅")
        except Exception as exc:
            st.error(f"Не удалось сохранить в GitHub: {exc}")


def calc_volume_liters(v_water_l: float, p_mpa: float) -> float:
    if p_mpa <= 0 or v_water_l <= 0:
        return 0.0
    return (v_water_l * p_mpa * 10.0) / (1.0 + 0.0047 * p_mpa)


def get_status(p_cur: float) -> str:
    if p_cur <= 1.0:
        return "ЗАМЕНИТЬ"
    elif p_cur <= 3.0:
        return "КРИТИЧНЫЙ"
    return "В НОРМЕ"


def compute_metrics(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(
            columns=COLUMNS + ["Остаток_л", "Остаток_м3", "Расход_л", "% Заполнения", "Статус"]
        )

    out = df.copy().reset_index(drop=True)
    out["Прибор"] = out["Прибор"].fillna(DEFAULT_DEVICES[0]).astype(str)
    out["№ Баллона"] = out["№ Баллона"].fillna("").astype(str)
    out["V_л"] = pd.to_numeric(out["V_л"], errors="coerce").fillna(40.0)
    out["P_нач"] = pd.to_numeric(out["P_нач"], errors="coerce").fillna(15.0)
    out["P_тек"] = pd.to_numeric(out["P_тек"], errors="coerce").fillna(0.0)

    out["Остаток_л"] = out.apply(lambda r: calc_volume_liters(r["V_л"], r["P_тек"]), axis=1)
    out["Остаток_м3"] = out["Остаток_л"] / 1000.0

    consumptions = []
    last_by_key = {}

    for _, row in out.iterrows():
        key = (row["Прибор"].strip(), row["№ Баллона"].strip())
        v0 = calc_volume_liters(row["V_л"], row["P_нач"])
        rem_cur = row["Остаток_л"]
        p_cur = row["P_тек"]

        if key not in last_by_key:
            cons = v0 - rem_cur
        else:
            prev_p, prev_rem = last_by_key[key]
            if p_cur > prev_p:
                cons = v0 - rem_cur
            else:
                cons = prev_rem - rem_cur

        consumptions.append(cons)
        last_by_key[key] = (p_cur, rem_cur)

    out["Расход_л"] = consumptions
    out["% Заполнения"] = out.apply(
        lambda r: (r["P_тек"] / r["P_нач"] * 100.0) if r["P_нач"] > 0 else 0.0, axis=1
    )
    out["Статус"] = out["P_тек"].apply(get_status)
    return out


def p_to_angle_deg(p_val: float) -> float:
    clamped = max(0.0, min(P_MAX, float(p_val)))
    return 225.0 - (clamped / P_MAX) * 270.0


def make_tm2_gauge(p_cur: float, title_text: str, height: int = 460) -> go.Figure:
    fig = go.Figure()

    r_outer = 0.96
    r_tick_major = 0.78
    r_tick_minor = 0.86
    r_label = 0.63
    r_needle = 0.76
    r_tail = 0.16

    ring_angles = [math.radians(a) for a in range(0, 361, 3)]
    fig.add_trace(
        go.Scatter(
            x=[r_outer * math.cos(a) for a in ring_angles],
            y=[r_outer * math.sin(a) for a in ring_angles],
            mode="lines",
            fill="toself",
            fillcolor="#FFFFFF",
            line=dict(color="#4A90E2", width=7),
            hoverinfo="skip",
            showlegend=False,
        )
    )

    arc_deg = [225.0 - (i / 100.0) * 270.0 for i in range(101)]
    fig.add_trace(
        go.Scatter(
            x=[0.91 * math.cos(math.radians(a)) for a in arc_deg],
            y=[0.91 * math.sin(math.radians(a)) for a in arc_deg],
            mode="lines",
            line=dict(color="#1B3F66", width=2.5),
            hoverinfo="skip",
            showlegend=False,
        )
    )

    for p_tick in range(0, int(P_MAX) + 1):
        ang = math.radians(p_to_angle_deg(p_tick))
        is_major = (p_tick % 5 == 0)
        r_start = r_tick_major if is_major else r_tick_minor
        tick_color = "#C00000" if p_tick == 16 else ("#16365C" if is_major else "#3B6FA8")
        tick_width = 5.0 if is_major else 2.2

        fig.add_trace(
            go.Scatter(
                x=[r_start * math.cos(ang), 0.91 * math.cos(ang)],
                y=[r_start * math.sin(ang), 0.91 * math.sin(ang)],
                mode="lines",
                line=dict(color=tick_color, width=tick_width),
                hoverinfo="skip",
                showlegend=False,
            )
        )

        if is_major:
            fig.add_trace(
                go.Scatter(
                    x=[r_label * math.cos(ang)],
                    y=[r_label * math.sin(ang)],
                    mode="text",
                    text=[f"<b>{p_tick}</b>"],
                    textfont=dict(size=24, color="#16365C", family="Arial"),
                    hoverinfo="skip",
                    showlegend=False,
                )
            )

    fig.add_annotation(
        x=0.0, y=-0.30, text="<b>MPa</b>", showarrow=False,
        font=dict(size=24, color="#16365C")
    )
    fig.add_annotation(
        x=-0.42, y=-0.58, text="<b>ТМ2</b>", showarrow=False,
        font=dict(size=16, color="#333333")
    )
    fig.add_annotation(
        x=0.42, y=-0.58, text="<b>кл. 2,5</b>", showarrow=False,
        font=dict(size=16, color="#333333")
    )

    needle_ang = math.radians(p_to_angle_deg(p_cur))
    x_tip = r_needle * math.cos(needle_ang)
    y_tip = r_needle * math.sin(needle_ang)
    x_back = -r_tail * math.cos(needle_ang)
    y_back = -r_tail * math.sin(needle_ang)

    fig.add_trace(
        go.Scatter(
            x=[x_back, x_tip],
            y=[y_back, y_tip],
            mode="lines",
            line=dict(color="#111111", width=7.0),
            hovertemplate=f"Давление: {p_cur:.1f} МПа<extra></extra>",
            showlegend=False,
        )
    )

    fig.add_trace(
        go.Scatter(
            x=[x_tip],
            y=[y_tip],
            mode="markers",
            marker=dict(
                symbol="triangle-up",
                size=16,
                color="#111111",
                angle=-(p_to_angle_deg(p_cur) - 90.0),
            ),
            hoverinfo="skip",
            showlegend=False,
        )
    )

    fig.add_trace(
        go.Scatter(
            x=[0.0],
            y=[0.0],
            mode="markers",
            marker=dict(size=18, color="#1A1A1A", line=dict(color="#D9D9D9", width=2.5)),
            hoverinfo="skip",
            showlegend=False,
        )
    )

    fig.update_layout(
        title=dict(text=f"<b>{title_text}</b>", x=0.5, font=dict(size=18)),
        height=height,
        margin=dict(l=2, r=2, t=42, b=2),
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
        xaxis=dict(range=[-0.98, 0.98], visible=False, fixedrange=True),
        yaxis=dict(range=[-0.98, 0.98], visible=False, fixedrange=True, scaleanchor="x", scaleratio=1),
    )
    return fig


def build_report_text(
    report_date_str: str,
    total_m3: float,
    rows_info: list[dict],
    cyl_count: int,
) -> str:
    lines = [
        "ДОПОВІДНА ЗАПИСКА / ЗАЯВА",
        "",
        f"Станом на {report_date_str} у відділі досліджень матеріалів, речовин і виробів "
        f"Миколаївського НДЕКЦ, а саме у посудинах під тиском знаходиться "
        f"{fmt_ua_num(total_m3, 2)} м³ газу гелію марки \"5,0\", об'ємна доля 99,999%.",
        "",
        "Кількість вмісту гелію для окремого приладу ЗВТ:",
        "",
    ]
    for item in rows_info:
        lines.append(
            f"- {item['device']} | Залишок: {fmt_ua_num(item['rem_m3'], 2)} м³ | "
            f"Індекс використання: {item['usage']} | "
            f"Орієнтовний термін вистачання: {item['horizon']}"
        )

    lines.extend([
        "",
        f"У зв'язку із забезпеченням безперебійної роботи приладів та з метою забезпечення "
        f"службової діяльності відділу, прошу Вас придбати {cyl_count} балони з інертним "
        f"газом гелієм (40 л) стиснений, високої чистоти, марки \"5,0\", об'ємна доля 99,999%.",
    ])
    return "\n".join(lines)


st.title("Мониторинг гелиевых баллонов — 6 приборов")

if _get_github_cfg():
    st.caption("Хранилище: GitHub (`helium_log.csv`) — записи сохраняются между днями и перезапусками.")
else:
    st.caption("Хранилище: локальный `helium_log.csv` (добавьте `[github]` в Secrets для записи в репозиторий).")

df_raw = init_data()
df_calc = compute_metrics(df_raw)

extra_devices = [
    d for d in df_calc["Прибор"].dropna().unique().tolist()
    if str(d).strip() and d not in DEFAULT_DEVICES
]
grid_devices = (DEFAULT_DEVICES + extra_devices)[:6]
while len(grid_devices) < 6:
    grid_devices.append(f"Прибор {len(grid_devices) + 1}")

latest_map = {}
if not df_calc.empty:
    latest_rows = (
        df_calc.sort_values(["Дата", "№"])
        .groupby("Прибор", as_index=False)
        .last()
    )
    for _, r in latest_rows.iterrows():
        latest_map[str(r["Прибор"]).strip()] = r

st.subheader("Обзор всех 6 приборов (сетка 3×2)")

for row_idx in range(2):
    cols = st.columns(3)
    for col_idx in range(3):
        dev_name = grid_devices[row_idx * 3 + col_idx]
        with cols[col_idx]:
            if dev_name in latest_map:
                r = latest_map[dev_name]
                p_val = float(r["P_тек"])
                cyl_label = r["№ Баллона"] if str(r["№ Баллона"]).strip() else "—"
                st.plotly_chart(
                    make_tm2_gauge(p_val, f"{dev_name} | Баллон №{cyl_label}", height=460),
                    use_container_width=True,
                )
                rem_str = f"{r['Остаток_л']:,.0f}".replace(",", " ")
                st.caption(
                    f"P = {p_val:.1f} МПа | Дата: {r['Дата']} | Остаток: {rem_str} л "
                    f"({r['% Заполнения']:.1f}%) | Статус: {r['Статус']}"
                )
            else:
                st.plotly_chart(
                    make_tm2_gauge(0.0, f"{dev_name} (нет данных)", height=460),
                    use_container_width=True,
                )
                st.caption("P = 0.0 МПа | Замеров пока нет — добавьте запись ниже.")

st.divider()

st.subheader("Сводка по приборам")
if not df_calc.empty:
    summary_view = (
        df_calc.sort_values(["Прибор", "Дата", "№"])
        .groupby("Прибор", as_index=False)
        .last()[["Прибор", "№ Баллона", "Дата", "P_тек", "Остаток_л", "Расход_л", "% Заполнения", "Статус"]]
        .copy()
    )
    summary_view["P_тек"] = summary_view["P_тек"].map(lambda x: f"{x:.1f} МПа")
    summary_view["Остаток_л"] = summary_view["Остаток_л"].map(lambda x: f"{x:,.1f}".replace(",", " "))
    summary_view["Расход_л"] = summary_view["Расход_л"].map(lambda x: f"{x:,.1f}".replace(",", " "))
    summary_view["% Заполнения"] = summary_view["% Заполнения"].map(lambda x: f"{x:.1f}%")
    st.dataframe(summary_view, use_container_width=True, hide_index=True)
else:
    st.info("Журнал пока пуст.")

st.divider()

st.subheader("Формулировка для доповідної записки")

default_report_date = pd.Timestamp.today().date()
if not df_raw.empty:
    parsed_d = pd.to_datetime(df_raw["Дата"].iloc[-1], errors="coerce")
    if pd.notna(parsed_d):
        default_report_date = parsed_d.date()

rep_col1, rep_col2 = st.columns(2)
rep_date = rep_col1.date_input("Дата станом на:", value=default_report_date, key="rep_date")
cyl_to_buy = rep_col2.number_input("Кількість балонів (40 л, 5,0) для закупівлі:", min_value=1, max_value=50, value=3, step=1)

usage_options = ["щоденно", "за потреби", "за наявністю об'єктів", "не часто"]
rows_for_report = []
total_rem_m3 = 0.0

for dev_name in grid_devices:
    dev_sub = df_calc[df_calc["Прибор"] == dev_name] if not df_calc.empty else pd.DataFrame()
    rem_m3 = float(latest_map[dev_name]["Остаток_м3"]) if dev_name in latest_map else 0.0
    rem_l = float(latest_map[dev_name]["Остаток_л"]) if dev_name in latest_map else 0.0
    total_rem_m3 += rem_m3

    auto_horizon = estimate_horizon_str(dev_sub, rem_l)
    horizon_key = f"horizon_{dev_name}"
    auto_key = f"auto_horizon_{dev_name}"
    if horizon_key not in st.session_state or st.session_state.get(auto_key) != auto_horizon:
        st.session_state[horizon_key] = auto_horizon
        st.session_state[auto_key] = auto_horizon

    def_u = DEFAULT_USAGE_INDEX.get(dev_name, "за потреби")
    u_idx = usage_options.index(def_u) if def_u in usage_options else 1

    c_u, c_h = st.columns([1.2, 1.0])
    chosen_usage = c_u.selectbox(
        f"Індекс використання — {dev_name}",
        options=usage_options,
        index=u_idx,
        key=f"usage_{dev_name}",
    )
    chosen_horizon = c_h.text_input(
        f"Орієнтовний термін вистачання (авто) — {dev_name}",
        key=horizon_key,
    )
    rows_for_report.append({
        "device": dev_name,
        "rem_m3": rem_m3,
        "usage": chosen_usage,
        "horizon": chosen_horizon.strip() or "—",
    })

report_text = build_report_text(
    report_date_str=rep_date.strftime("%d.%m.%Y"),
    total_m3=total_rem_m3,
    rows_info=rows_for_report,
    cyl_count=int(cyl_to_buy),
)

st.code(report_text, language="text")
st.download_button(
    label="Скачати текст доповідної (.txt)",
    data=report_text.encode("utf-8"),
    file_name=f"dopovidna_helium_{rep_date.strftime('%Y-%m-%d')}.txt",
    mime="text/plain; charset=utf-8",
)

st.divider()

st.subheader("Добавить новый замер")

if not df_raw.empty:
    next_num = int(pd.to_numeric(df_raw["№"], errors="coerce").max() or 0) + 1
    parsed_last_date = pd.to_datetime(df_raw["Дата"].iloc[-1], errors="coerce")
    default_date = (
        parsed_last_date + pd.DateOffset(months=1)
        if pd.notna(parsed_last_date)
        else pd.Timestamp.today()
    )
    default_dev = str(df_raw["Прибор"].iloc[-1] or DEFAULT_DEVICES[0])
    default_op = str(df_raw["Пост / Оператор"].iloc[-1] or "")
    default_cyl = str(df_raw["№ Баллона"].iloc[-1] or "")
    default_v = float(pd.to_numeric(df_raw["V_л"].iloc[-1], errors="coerce") or 40.0)
    default_p0 = float(pd.to_numeric(df_raw["P_нач"].iloc[-1], errors="coerce") or 15.0)
else:
    next_num = 1
    default_date = pd.Timestamp.today()
    default_dev = DEFAULT_DEVICES[0]
    default_op = ""
    default_cyl = ""
    default_v = 40.0
    default_p0 = 15.0

dev_options = grid_devices if default_dev in grid_devices else [default_dev] + grid_devices

with st.form("add_reading_form", clear_on_submit=True):
    row1_c1, row1_c2, row1_c3, row1_c4 = st.columns(4)
    f_date = row1_c1.date_input("Дата", value=default_date)
    f_dev = row1_c2.selectbox("Прибор", options=dev_options, index=dev_options.index(default_dev))
    f_op = row1_c3.text_input("Пост / Оператор", value=default_op)
    f_cyl = row1_c4.text_input("№ Баллона", value=default_cyl)

    row2_c1, row2_c2, row2_c3 = st.columns(3)
    f_v = row2_c1.number_input("V баллона, л", min_value=1.0, max_value=200.0, value=default_v, step=5.0)
    f_p0 = row2_c2.number_input("P нач., МПа", min_value=0.1, max_value=30.0, value=default_p0, step=0.5)
    f_p1 = row2_c3.number_input("P тек., МПа", min_value=0.0, max_value=30.0, value=10.0, step=0.5)

    submitted = st.form_submit_button("Добавить запись в журнал")
    if submitted:
        new_entry = pd.DataFrame([{
            "№": next_num,
            "Дата": f_date.strftime("%Y-%m-%d"),
            "Прибор": f_dev,
            "Пост / Оператор": f_op,
            "№ Баллона": f_cyl,
            "V_л": float(f_v),
            "P_нач": float(f_p0),
            "P_тек": float(f_p1),
        }])
        updated = pd.concat([df_raw, new_entry], ignore_index=True)
        save_data(updated, f"Замер №{next_num}: {f_dev} ({f_p1:.1f} МПа)")
        st.rerun()

st.divider()

st.subheader("Журнал замеров")

filter_options = ["Все приборы"] + grid_devices
selected_filter = st.selectbox("Показать в журнале:", options=filter_options)

with st.expander("Управление журналом"):
    confirm_clear = st.checkbox("Подтверждаю очистку всех записей из журнала")
    if st.button("Очистить журнал", disabled=not confirm_clear):
        empty_df = pd.DataFrame(columns=COLUMNS)
        save_data(empty_df, "Очистка журнала helium_log.csv")
        st.rerun()

if not df_calc.empty:
    table_src = (
        df_calc
        if selected_filter == "Все приборы"
        else df_calc[df_calc["Прибор"] == selected_filter]
    )
    display_df = table_src.copy()
    display_df["Остаток_л"] = display_df["Остаток_л"].map(lambda x: f"{x:,.3f}".replace(",", " "))
    display_df["Остаток_м3"] = display_df["Остаток_м3"].map(lambda x: f"{x:.3f}")
    display_df["Расход_л"] = display_df["Расход_л"].map(lambda x: f"{x:,.3f}".replace(",", " "))
    display_df["% Заполнения"] = display_df["% Заполнения"].map(lambda x: f"{x:.1f}%")
    st.dataframe(display_df, use_container_width=True, hide_index=True)
else:
    st.dataframe(pd.DataFrame(columns=df_calc.columns), use_container_width=True, hide_index=True)

excel_path = "helium_report.xlsx"
with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
    df_calc.to_excel(writer, index=False, sheet_name="Учёт гелия")

with open(excel_path, "rb") as f:
    st.download_button(
        label="Скачать таблицу в Excel (.xlsx)",
        data=f,
        file_name="helium_report.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
