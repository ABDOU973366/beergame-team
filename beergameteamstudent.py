import json,os ,random,time
import matplotlib.pyplot as plt
import psycopg2
import streamlit as st
from streamlit_autorefresh import st_autorefresh


# =========================================================
# Beer Game Simulation
# Einfaches studentisches Projekt mit Streamlit und Postgres
# =========================================================

ROLES = ["retailer", "wholesaler", "distributor", "factory"]
MAX_ROUNDS = 60

# 1 Sekunde = 2 Spieltage
MIN_DELAY_DAYS = 5
MAX_DELAY_DAYS = 30

st.set_page_config(page_title="Beer Game", layout="wide")


# =========================================================
# Kleine Hilfsfunktionen
# =========================================================
def customer_demand():
    return random.randint(30, 300)


def random_delay():
    return random.randint(MIN_DELAY_DAYS, MAX_DELAY_DAYS)


def days_to_seconds(days):
    return days / 2.0


def round_to_day(index):
    return index * 5


def empty_visible_orders():
    return {
        "retailer": None,
        "wholesaler": None,
        "distributor": None,
        "factory": None
    }


def parse_state_value(state_value):
    if state_value is None:
        return None
    if isinstance(state_value, dict):
        return state_value
    return json.loads(state_value)


# =========================================================
# Datenbank
# =========================================================
def get_database_url():
    try:
        if "DATABASE_URL" in st.secrets:
            return st.secrets["DATABASE_URL"]
    except Exception:
        pass

    db_url = os.environ.get("DATABASE_URL")
    if db_url:
        return db_url

    raise RuntimeError("DATABASE_URL wurde nicht gefunden.")


def connect_db():
    return psycopg2.connect(get_database_url())


def create_tables():
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS rooms (
            room_id TEXT PRIMARY KEY,
            round_num INTEGER NOT NULL,
            customer INTEGER NOT NULL,
            processing INTEGER NOT NULL DEFAULT 0,
            is_initialized INTEGER NOT NULL DEFAULT 0,
            state TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS players (
            room_id TEXT NOT NULL,
            role TEXT NOT NULL,
            name TEXT NOT NULL,
            start_inventory INTEGER,
            PRIMARY KEY (room_id, role)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            room_id TEXT NOT NULL,
            round_num INTEGER NOT NULL,
            role TEXT NOT NULL,
            qty INTEGER NOT NULL,
            PRIMARY KEY (room_id, round_num, role)
        )
    """)

    conn.commit()
    cur.close()
    conn.close()


@st.cache_resource
def init_app():
    create_tables()
    return True


def test_db_connection():
    conn = None
    cur = None

    try:
        conn = connect_db()
        cur = conn.cursor()
        cur.execute("SELECT 1;")
        cur.fetchone()
        return True, "Database connection successful."
    except Exception as e:
        return False, f"Database connection failed: {e}"
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


# =========================================================
# Spielzustand
# =========================================================
def make_player(name, start_inventory):
    return {
        "name": name,
        "inventory": int(start_inventory),
        "backlog": 0,
        "cost": 0.0,
        "history_inventory": [int(start_inventory)],
        "history_cost": [0.0],
        "history_backlog": [0]
    }


def add_shipment(lane, qty):
    lane.append({
        "qty": int(qty),
        "arrival_time": time.time() + days_to_seconds(random_delay())
    })


def take_arrived_shipments(lane):
    now = time.time()
    total = 0
    remaining = []

    for item in lane:
        if now >= item["arrival_time"]:
            total += item["qty"]
        else:
            remaining.append(item)

    lane[:] = remaining
    return total


def play_step(player, demand_qty, incoming_qty):
    player["inventory"] += incoming_qty

    total_need = demand_qty + player["backlog"]
    shipped = min(player["inventory"], total_need)

    player["inventory"] -= shipped
    player["backlog"] = total_need - shipped

    # einfache Kostenfunktion
    player["cost"] += player["inventory"] * 0.5 + player["backlog"] * 1.0

    player["history_inventory"].append(player["inventory"])
    player["history_cost"].append(player["cost"])
    player["history_backlog"].append(player["backlog"])

    return shipped


def new_game_state(start_inventories):
    state = {
        "players": {
            "retailer": make_player("Einzelhändler", start_inventories["retailer"]),
            "wholesaler": make_player("Großhändler", start_inventories["wholesaler"]),
            "distributor": make_player("Distributor", start_inventories["distributor"]),
            "factory": make_player("Fabrik", start_inventories["factory"])
        },
        "lanes": {
            "to_retailer": [],
            "to_wholesaler": [],
            "to_distributor": [],
            "to_factory": []
        },
        "visible_orders": empty_visible_orders(),
        "incoming_shipments": {
            "retailer": 0,
            "wholesaler": 0,
            "distributor": 0,
            "factory": 0
        }
    }

    # Anfangslieferungen
    for lane_name in state["lanes"]:
        add_shipment(state["lanes"][lane_name], 4)
        add_shipment(state["lanes"][lane_name], 4)

    return state


def play_round(state, customer, orders):
    arrived = {
        "retailer": take_arrived_shipments(state["lanes"]["to_retailer"]),
        "wholesaler": take_arrived_shipments(state["lanes"]["to_wholesaler"]),
        "distributor": take_arrived_shipments(state["lanes"]["to_distributor"]),
        "factory": take_arrived_shipments(state["lanes"]["to_factory"])
    }

    state["incoming_shipments"] = arrived
    p = state["players"]

    play_step(p["retailer"], customer, arrived["retailer"])
    to_retailer = play_step(p["wholesaler"], orders["retailer"], arrived["wholesaler"])
    to_wholesaler = play_step(p["distributor"], orders["wholesaler"], arrived["distributor"])
    to_distributor = play_step(p["factory"], orders["distributor"], arrived["factory"])

    add_shipment(state["lanes"]["to_retailer"], to_retailer)
    add_shipment(state["lanes"]["to_wholesaler"], to_wholesaler)
    add_shipment(state["lanes"]["to_distributor"], to_distributor)
    add_shipment(state["lanes"]["to_factory"], orders["factory"])


# =========================================================
# Raumfunktionen
# =========================================================
def create_room(room_id):
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO rooms (room_id, round_num, customer, processing, is_initialized, state)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (room_id) DO NOTHING
    """, (room_id, 1, customer_demand(), 0, 0, None))

    conn.commit()
    cur.close()
    conn.close()


def get_room(room_id):
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        SELECT round_num, customer, processing, is_initialized, state
        FROM rooms
        WHERE room_id = %s
    """, (room_id,))
    row = cur.fetchone()

    cur.close()
    conn.close()

    if not row:
        return None

    return {
        "round": row[0],
        "customer": row[1],
        "processing": row[2],
        "is_initialized": row[3],
        "state": parse_state_value(row[4])
    }


def get_players(room_id):
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        SELECT role, name, start_inventory
        FROM players
        WHERE room_id = %s
    """, (room_id,))
    rows = cur.fetchall()

    cur.close()
    conn.close()

    result = {}
    for role, name, start_inventory in rows:
        result[role] = {
            "name": name,
            "start_inventory": start_inventory
        }
    return result


def join_room(room_id, role, name):
    conn = connect_db()
    cur = conn.cursor()

    try:
        cur.execute("""
            INSERT INTO players (room_id, role, name, start_inventory)
            VALUES (%s, %s, %s, %s)
        """, (room_id, role, name, None))
        conn.commit()
        return True
    except psycopg2.IntegrityError:
        conn.rollback()
        return False
    finally:
        cur.close()
        conn.close()


def set_player_start_inventory(room_id, role, start_inventory):
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        UPDATE players
        SET start_inventory = %s
        WHERE room_id = %s AND role = %s
    """, (int(start_inventory), room_id, role))

    conn.commit()
    cur.close()
    conn.close()


def get_player_start_inventory(room_id, role):
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        SELECT start_inventory
        FROM players
        WHERE room_id = %s AND role = %s
    """, (room_id, role))
    row = cur.fetchone()

    cur.close()
    conn.close()

    if not row:
        return None
    return row[0]


def room_is_ready_to_start(room_id):
    players = get_players(room_id)

    if len(players) != 4:
        return False

    for role in ROLES:
        if role not in players:
            return False
        if players[role]["start_inventory"] is None:
            return False

    return True


def initialize_game_if_ready(room_id):
    room = get_room(room_id)

    if not room:
        return

    if room["is_initialized"] == 1:
        return

    if not room_is_ready_to_start(room_id):
        return

    players = get_players(room_id)
    start_inventories = {
        role: players[role]["start_inventory"] for role in ROLES
    }

    state = new_game_state(start_inventories)

    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        UPDATE rooms
        SET is_initialized = 1, state = %s
        WHERE room_id = %s
    """, (json.dumps(state), room_id))

    conn.commit()
    cur.close()
    conn.close()


def save_state(room_id, state):
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        UPDATE rooms
        SET state = %s
        WHERE room_id = %s
    """, (json.dumps(state), room_id))

    conn.commit()
    cur.close()
    conn.close()


def reset_room(room_id):
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("DELETE FROM players WHERE room_id = %s", (room_id,))
    cur.execute("DELETE FROM orders WHERE room_id = %s", (room_id,))
    cur.execute("""
        UPDATE rooms
        SET round_num = %s, customer = %s, processing = %s, is_initialized = %s, state = %s
        WHERE room_id = %s
    """, (1, customer_demand(), 0, 0, None, room_id))

    conn.commit()
    cur.close()
    conn.close()


# =========================================================
# Bestellungen
# =========================================================
def get_orders(room_id, round_num):
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        SELECT role, qty
        FROM orders
        WHERE room_id = %s AND round_num = %s
    """, (room_id, round_num))
    rows = cur.fetchall()

    cur.close()
    conn.close()

    return {role: qty for role, qty in rows}


def send_order(room_id, round_num, role, qty):
    conn = connect_db()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO orders (room_id, round_num, role, qty)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (room_id, round_num, role)
        DO UPDATE SET qty = EXCLUDED.qty
    """, (room_id, round_num, role, int(qty)))

    conn.commit()
    cur.close()
    conn.close()


def update_visible_order_now(room_id, sender_role, qty):
    room = get_room(room_id)

    if not room:
        return
    if not room["state"]:
        return

    state = room["state"]

    if sender_role == "retailer":
        state["visible_orders"]["wholesaler"] = int(qty)
    elif sender_role == "wholesaler":
        state["visible_orders"]["distributor"] = int(qty)
    elif sender_role == "distributor":
        state["visible_orders"]["factory"] = int(qty)

    save_state(room_id, state)


def process_round(room_id):
    conn = connect_db()
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT round_num, customer, processing, is_initialized, state
            FROM rooms
            WHERE room_id = %s
            FOR UPDATE
        """, (room_id,))
        row = cur.fetchone()

        if not row:
            conn.rollback()
            return False

        round_num, customer, processing, is_initialized, state_text = row

        if is_initialized != 1:
            conn.rollback()
            return False

        if processing == 1:
            conn.rollback()
            return False

        cur.execute("""
            SELECT role, qty
            FROM orders
            WHERE room_id = %s AND round_num = %s
        """, (room_id, round_num))
        rows = cur.fetchall()
        orders = {role: qty for role, qty in rows}

        if len(orders) < 4:
            conn.rollback()
            return False

        if not all(role in orders for role in ROLES):
            conn.rollback()
            return False

        cur.execute("""
            UPDATE rooms
            SET processing = 1
            WHERE room_id = %s
        """, (room_id,))

        state = parse_state_value(state_text)
        play_round(state, customer, orders)

        if round_num >= MAX_ROUNDS:
            cur.execute("""
                UPDATE rooms
                SET processing = 0, state = %s
                WHERE room_id = %s
            """, (json.dumps(state), room_id))
            conn.commit()
            return True

        state["visible_orders"] = empty_visible_orders()

        cur.execute("""
            UPDATE rooms
            SET round_num = %s, customer = %s, processing = 0, state = %s
            WHERE room_id = %s
        """, (round_num + 1, customer_demand(), json.dumps(state), room_id))

        conn.commit()
        return True

    except Exception:
        conn.rollback()
        return False
    finally:
        cur.close()
        conn.close()


# =========================================================
# Reihenfolge
# =========================================================
def get_role_status(room, current_orders, my_role):
    state = room["state"]

    if my_role == "retailer":
        return {
            "can_play": True,
            "label": "Kundennachfrage",
            "value": room["customer"]
        }

    if my_role == "wholesaler":
        value = state["visible_orders"]["wholesaler"]
        return {
            "can_play": ("retailer" in current_orders) and (value is not None),
            "label": "Bestellung vom Einzelhändler",
            "value": value
        }

    if my_role == "distributor":
        value = state["visible_orders"]["distributor"]
        return {
            "can_play": ("wholesaler" in current_orders) and (value is not None),
            "label": "Bestellung vom Großhändler",
            "value": value
        }

    value = state["visible_orders"]["factory"]
    return {
        "can_play": ("distributor" in current_orders) and (value is not None),
        "label": "Bestellung vom Distributor",
        "value": value
    }


# =========================================================
# Diagramme
# =========================================================
def build_days_axis(history_values):
    return [round_to_day(i) for i in range(len(history_values))]


def make_readable_xticks(days):
    if not days:
        return [0, 5]

    max_day = days[-1]

    if max_day <= 50:
        step = 5
    elif max_day <= 100:
        step = 10
    elif max_day <= 200:
        step = 20
    else:
        step = 25

    xticks = list(range(0, max_day + 1, step))

    if xticks[-1] != max_day:
        xticks.append(max_day)

    return xticks


def prepare_chart_axis(ax, days, all_values):
    if len(days) <= 1:
        ax.set_xlim(0, 5)
        ax.set_xticks([0, 5])
    else:
        ax.set_xlim(0, days[-1])
        ax.set_xticks(make_readable_xticks(days))

    y_min = min(all_values)
    y_max = max(all_values)

    if y_min == y_max:
        ax.set_ylim(y_min - 1, y_max + 1)
    else:
        margin = max(1, (y_max - y_min) * 0.1)
        ax.set_ylim(y_min - margin, y_max + margin)

    ax.grid(True, linestyle="--", alpha=0.35)
    ax.tick_params(axis="x", labelrotation=45)
    ax.tick_params(axis="both", labelsize=10)


def style_chart(ax, title, ylabel):
    ax.set_title(title, fontsize=15)
    ax.set_xlabel("Tage")
    ax.set_ylabel(ylabel)
    ax.legend()


def draw_inventory_chart(players_state):
    y1 = players_state["retailer"]["history_inventory"]
    y2 = players_state["wholesaler"]["history_inventory"]
    y3 = players_state["distributor"]["history_inventory"]
    y4 = players_state["factory"]["history_inventory"]

    days = build_days_axis(y1)
    all_values = y1 + y2 + y3 + y4

    fig, ax = plt.subplots(figsize=(12, 5))
    ax.plot(days, y1, label="Einzelhändler", linewidth=2)
    ax.plot(days, y2, label="Großhändler", linewidth=2)
    ax.plot(days, y3, label="Distributor", linewidth=2)
    ax.plot(days, y4, label="Fabrik", linewidth=2)

    prepare_chart_axis(ax, days, all_values)
    style_chart(ax, "Lagerbestand ab Spielbeginn", "Lagerbestand")
    fig.tight_layout()
    return fig


def draw_cost_chart(players_state):
    y1 = players_state["retailer"]["history_cost"]
    y2 = players_state["wholesaler"]["history_cost"]
    y3 = players_state["distributor"]["history_cost"]
    y4 = players_state["factory"]["history_cost"]

    days = build_days_axis(y1)
    all_values = y1 + y2 + y3 + y4

    fig, ax = plt.subplots(figsize=(12, 5))
    ax.plot(days, y1, label="Einzelhändler", linewidth=2)
    ax.plot(days, y2, label="Großhändler", linewidth=2)
    ax.plot(days, y3, label="Distributor", linewidth=2)
    ax.plot(days, y4, label="Fabrik", linewidth=2)

    prepare_chart_axis(ax, days, all_values)
    style_chart(ax, "Gesamtkosten ab Spielbeginn", "Kosten")
    fig.tight_layout()
    return fig


def draw_backlog_chart(players_state):
    y1 = players_state["retailer"]["history_backlog"]
    y2 = players_state["wholesaler"]["history_backlog"]
    y3 = players_state["distributor"]["history_backlog"]
    y4 = players_state["factory"]["history_backlog"]

    days = build_days_axis(y1)
    all_values = y1 + y2 + y3 + y4

    fig, ax = plt.subplots(figsize=(12, 5))
    ax.plot(days, y1, label="Einzelhändler", linewidth=2)
    ax.plot(days, y2, label="Großhändler", linewidth=2)
    ax.plot(days, y3, label="Distributor", linewidth=2)
    ax.plot(days, y4, label="Fabrik", linewidth=2)

    prepare_chart_axis(ax, days, all_values)
    style_chart(ax, "Rückstand ab Spielbeginn", "Rückstand")
    fig.tight_layout()
    return fig


# =========================================================
# App starten
# =========================================================
init_app()

st.markdown(
    """
    <h1 style='text-align: center; font-size: 46px;'>🍺 Beer Game</h1>
    <h3 style='text-align: center; color: gray; font-weight: normal;'>
        Entwicklung einer Simulationsumgebung basierend auf dem MIT Beer Game
    </h3>
    """,
    unsafe_allow_html=True
)

if "my_name" not in st.session_state:
    st.session_state.my_name = ""

if "my_role" not in st.session_state:
    st.session_state.my_role = None


# =========================================================
# Sidebar
# =========================================================
room_id = st.sidebar.text_input("Raum-ID", "room1").strip()

if st.sidebar.button("Test DB Connection"):
    ok, message = test_db_connection()
    if ok:
        st.sidebar.success(message)
    else:
        st.sidebar.error(message)

if room_id:
    create_room(room_id)

initialize_game_if_ready(room_id)

room = get_room(room_id) if room_id else None
players = get_players(room_id) if room_id else {}

if room and room["round"] < MAX_ROUNDS:
    st_autorefresh(interval=30000, key="beer_auto_refresh")

st.sidebar.write("## Spieler im Raum")
for role_name in ROLES:
    info = players.get(role_name)
    shown_name = info["name"] if info else "---"
    st.sidebar.write(f"*{role_name}*: {shown_name}")

if st.sidebar.button("Raum zurücksetzen"):
    reset_room(room_id)
    st.session_state.my_name = ""
    st.session_state.my_role = None
    st.rerun()


# =========================================================
# Hauptbereich
# =========================================================
left_col, right_col = st.columns(2)

with left_col:
    st.subheader("Raum beitreten")

    name_input = st.text_input("Dein Name", value=st.session_state.my_name)
    role_input = st.selectbox("Wähle deine Rolle", ROLES)

    if st.button("Beitreten"):
        if not room_id:
            st.error("Bitte eine Raum-ID eingeben.")
        elif not name_input.strip():
            st.error("Bitte deinen Namen eingeben.")
        else:
            ok = join_room(room_id, role_input, name_input.strip())
            if ok:
                st.session_state.my_name = name_input.strip()
                st.session_state.my_role = role_input
                st.rerun()
            else:
                st.error("Diese Rolle ist bereits vergeben.")

with right_col:
    st.subheader("Raumstatus")

    if room:
        if room["is_initialized"] == 0:
            joined_count = len(players)
            saved_count = sum(
                1 for role in ROLES
                if role in players and players[role]["start_inventory"] is not None
            )

            st.write(f"*Spieler beigetreten:* {joined_count}/4")
            st.write(f"*Anfangsbestände gespeichert:* {saved_count}/4")
            st.write("*Reihenfolge:* Retailer → Wholesaler → Distributor → Factory")
            st.info("Das Spiel startet erst, wenn alle vier Rollen beigetreten sind und ihren Anfangsbestand gespeichert haben.")
        else:
            current_orders = get_orders(room_id, room["round"])
            game_finished = room["round"] >= MAX_ROUNDS and len(current_orders) == 4

            st.write(f"*Aktuelle Runde:* {room['round']}")
            st.write(f"*Bestellungen gesendet:* {len(current_orders)}/4")
            st.write("*Reihenfolge:* Retailer → Wholesaler → Distributor → Factory")
            st.write(f"*Maximale Rundenzahl:* {MAX_ROUNDS}")

            if st.session_state.my_role == "retailer" and not game_finished:
                st.write(f"*Kundennachfrage:* {room['customer']}")

            if game_finished:
                st.success("Das Spiel ist beendet.")

            for role_name in ROLES:
                status = "✅" if role_name in current_orders else "⏳"
                st.write(f"{role_name}: {status}")
    else:
        st.info("Kein Raum gefunden.")


# =========================================================
# Eigene Rolle anzeigen
# =========================================================
if st.session_state.my_role and room:
    my_role = st.session_state.my_role

    st.markdown("---")
    st.subheader(f"Meine Rolle: {my_role}")

    # Vor Spielbeginn
    if room["is_initialized"] == 0:
        my_start_inventory = get_player_start_inventory(room_id, my_role)

        if my_start_inventory is None:
            start_value = st.number_input(
                "Dein Anfangsbestand",
                min_value=0,
                value=12,
                step=1,
                key=f"start_{my_role}"
            )

            if st.button("Anfangsbestand speichern"):
                set_player_start_inventory(room_id, my_role, start_value)
                initialize_game_if_ready(room_id)
                st.rerun()
        else:
            st.success(f"Dein Anfangsbestand wurde gespeichert: {my_start_inventory}")

        st.info("Jeder Spieler legt nur seinen eigenen Anfangsbestand fest.")

    # Spiel läuft
    else:
        current_orders = get_orders(room_id, room["round"])
        game_finished = room["round"] >= MAX_ROUNDS and len(current_orders) == 4
        already_sent = my_role in current_orders

        state = room["state"]
        me = state["players"][my_role]
        role_status = get_role_status(room, current_orders, my_role)

        c1, c2, c3 = st.columns(3)
        c1.metric("Lagerbestand", me["inventory"])
        c2.metric("Rückstand", me["backlog"])
        c3.metric("Gesamtkosten", f"{me['cost']:.1f}")

        st.caption("Tag 0 zeigt den Anfangsbestand vor Beginn der ersten Runde.")

        c4, c5 = st.columns(2)

        if game_finished or already_sent:
            c4.info("Aktuelle Bestellung: None")
        else:
            if role_status["can_play"]:
                c4.info(f"{role_status['label']}: {role_status['value']}")
            else:
                c4.warning("Du musst warten, bis du an der Reihe bist.")

        c5.info(f"Eingehende Lieferung: {state['incoming_shipments'][my_role]}")

        if game_finished:
            st.success("Das Spiel ist abgeschlossen.")
        else:
            st.write("### Bestellung senden")

            if already_sent:
                st.success("Deine Bestellung wurde bereits gesendet.")
            else:
                if role_status["can_play"]:
                    qty = st.number_input(
                        "Bestellmenge",
                        min_value=0,
                        value=5,
                        step=1,
                        key=f"qty_{my_role}_{room['round']}"
                    )

                    if st.button("Bestellung absenden"):
                        send_order(room_id, room["round"], my_role, qty)

                        if my_role != "factory":
                            update_visible_order_now(room_id, my_role, qty)

                        process_round(room_id)
                        st.rerun()
                else:
                    st.info("Noch nicht an der Reihe. Bitte warten.")

        current_orders = get_orders(room_id, room["round"])
        if not game_finished and len(current_orders) == 4:
            process_round(room_id)
            st.rerun()

        show_charts = st.checkbox("Diagramme anzeigen", value=False, key="show_charts")

        if show_charts:
            latest_room = get_room(room_id)
            latest_state = latest_room["state"]
            players_state = latest_state["players"]

            st.markdown("---")
            st.subheader("Diagramme")

            st.markdown("### Lagerbestandsdiagramm")
            st.pyplot(draw_inventory_chart(players_state), use_container_width=True)

            st.markdown("### Kostendiagramm")
            st.pyplot(draw_cost_chart(players_state), use_container_width=True)

            st.markdown("### Rückstandsdiagramm")
            st.pyplot(draw_backlog_chart(players_state), use_container_width=True)

else:
    st.info("Bitte zuerst einem Raum beitreten, um zu spielen.")