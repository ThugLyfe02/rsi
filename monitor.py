"""Recompute per-policy agreement windows from unique committed observations."""

def healthy(db, generation):
    rows = db.execute('SELECT agree FROM replies WHERE generation=? ORDER BY rowid DESC LIMIT 10000',
                      (generation,)).fetchall()
    if len(rows) < 10000:
        return False
    return sum(x[0] for x in rows) >= 9999


def circuit(db, generation):
    # Open on 3 consecutive mismatches. Recover after 100 consecutive matches.
    rows = db.execute('SELECT agree FROM replies WHERE generation=? ORDER BY rowid DESC LIMIT 100',
                      (generation,)).fetchall()
    db.execute('CREATE TABLE IF NOT EXISTS breaker(gen INTEGER PRIMARY KEY, opened INTEGER)')
    old = db.execute('SELECT opened FROM breaker WHERE gen=?',(generation,)).fetchone()
    opened = bool(old and old[0])
    if len(rows) >= 3 and not any(x[0] for x in rows[:3]):
        opened = True
    elif len(rows) == 100 and all(x[0] for x in rows):
        opened = False
    db.execute('INSERT OR REPLACE INTO breaker VALUES(?,?)',(generation,int(opened)))
    return opened
