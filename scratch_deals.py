import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.row_factory = sqlite3.Row
for m in conn.execute("SELECT * FROM movements ORDER BY move_date, sort_order"):
    print(f"{m['move_code']} {m['move_date']} {m['stage']:<10} {m['movement_type']:<13} {m['location']:<11} "
          f"win={m['window_start']}..{m['window_end']} insp={m['inspector']} | {(m['description'] or '').replace(chr(10), ' // ')[:90]}")
    for d in conn.execute("SELECT * FROM deal_legs WHERE movement_id=?", (m["id"],)):
        print(f"     {d['side']:<8} {d['trade_number'] or '-':<17} cp={d['counterparty']!s:<18} {d['grade']!s:<11} "
              f"{d['incoterm']!s:<4} {d['contract_qty']!s:>8} {d['contract_unit']:<4} x{d['est_bbl_per_unit']} "
              f"platts={d['is_platts_window']} term={d['term_stem']}/{d['term_lifting_no']}")
    for t in conn.execute("SELECT * FROM tank_legs WHERE movement_id=?", (m["id"],)):
        print(f"     TANK {t['tank_id']:<7} planned={t['planned_bbl']} actual={t['actual_bbl']}")
