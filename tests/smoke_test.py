"""
End-to-end smoke test for the Govt Corruption Server.

Runs the whole API in-process via FastAPI's TestClient (no live server needed) and
asserts that every endpoint works AND that the analytics actually fire (non-empty
anomalies / conflicts), not merely that the server returns 200.

Usage:
    # against the mock dataset (default ./data)
    .venv/bin/python -m tests.smoke_test

    # against the real dataset
    GOVT_DATA_DIR="$(pwd)/data/real" .venv/bin/python -m tests.smoke_test

Exit code is non-zero if any check fails. Optional datasets (lobbying, legislators,
prosecutions) are tested only when they are actually loaded, so the same test passes
whether or not the supplementary CSVs are present.
"""
import sys

from fastapi.testclient import TestClient

from app.main import app

failures = []


def check(name, cond, extra=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {extra}")
    if not cond:
        failures.append(name)


def run():
    with TestClient(app) as c:  # context manager triggers lifespan (data load)
        # --- health / discovery ---------------------------------------------
        h = c.get("/api/health").json()
        check("health ok", h["status"] == "ok" and h["data_loaded"],
              f"trades={h['trades_rows']} contribs={h['contributions_rows']} pols={h['politicians']}")
        check("health reports optional datasets", isinstance(h.get("optional_datasets"), dict),
              f"{h.get('optional_datasets')}")

        caps = c.get("/api/capabilities").json()
        check("capabilities", len(caps["endpoints"]) >= 10 and len(caps["industries"]) == 8,
              f"{len(caps['endpoints'])} endpoints")

        # --- politicians ----------------------------------------------------
        pols = c.get("/api/politicians").json()
        check("politicians non-empty", len(pols) > 0, f"count={len(pols)}")
        r = c.get("/api/politicians", params={"chamber": "Senate"}).json()
        check("politicians chamber filter", all(p["chamber"] == "Senate" for p in r), f"senate={len(r)}")

        # --- trades ---------------------------------------------------------
        t = c.get("/api/trades", params={"page_size": 5}).json()
        check("trades paginated", len(t["items"]) == 5 and t["total"] > 5,
              f"total={t['total']} pages={t['total_pages']}")
        r = c.get("/api/trades", params={"min_amount": 250000}).json()
        check("trades min_amount filter", all(it["amount_range_min"] >= 250000 for it in r["items"]),
              f"matched={r['total']}")

        # --- anomalies ------------------------------------------------------
        late = c.get("/api/anomalies/late-disclosures").json()
        check("late-disclosures non-empty", len(late) > 0, f"count={len(late)}")
        check("late-disclosures sorted & >45d",
              all(d["disclosure_latency_days"] > 45 for d in late) and
              all(late[i]["disclosure_latency_days"] >= late[i + 1]["disclosure_latency_days"]
                  for i in range(len(late) - 1)),
              f"worst={late[0]['disclosure_latency_days']}d" if late else "")

        # --- influence profile (must produce a real conflict somewhere) -----
        profiled = None
        for p in pols[:60]:
            pr = c.get(f"/api/politicians/{p['politician_name']}/influence-profile").json()
            if pr.get("conflict_count", 0) > 0:
                profiled = pr
                break
        check("influence-profile fires conflicts", profiled is not None,
              f"{profiled['politician_name']}: {profiled['conflict_count']} conflicts" if profiled else "none found")

        # --- cross-dataset influence ----------------------------------------
        ind = c.get("/api/influence/industries").json()
        check("influence/industries", len(ind) == 8 and ind[0]["total_money"] >= ind[-1]["total_money"],
              f"top={ind[0]['industry']} ${ind[0]['total_money']:,.0f}")

        # --- monitoring -----------------------------------------------------
        a = c.get("/api/alerts").json()
        check("alerts non-empty", a["late_disclosure_count"] > 0 and a["potential_conflict_count"] > 0,
              f"late={a['late_disclosure_count']} conflicts={a['potential_conflict_count']}")
        check("stats", c.get("/api/stats").status_code == 200)

        # --- supplementary datasets (generic layer) -------------------------
        ds = c.get("/api/datasets").json()
        check("datasets listed", len(ds) >= 1, f"{[(d['name'], d['loaded']) for d in ds]}")
        for d in ds:
            if d["loaded"]:
                page = c.get(f"/api/datasets/{d['name']}", params={"page_size": 3}).json()
                check(f"dataset '{d['name']}' readable",
                      page["total"] > 0 and len(page["columns"]) > 0,
                      f"rows={page['total']} cols={len(page['columns'])}")
            else:
                # unloaded -> clean 404, not a crash
                check(f"dataset '{d['name']}' 404 when absent",
                      c.get(f"/api/datasets/{d['name']}").status_code == 404)
        check("unknown dataset 404", c.get("/api/datasets/bogus").status_code == 404)

        # --- error handling -------------------------------------------------
        check("404 missing politician",
              c.get("/api/politicians/Nobody%20Here/influence-profile").status_code == 404)
        check("400 bad enum", c.get("/api/trades", params={"transaction_type": "Hold"}).status_code == 400)
        check("400 bad min_amount", c.get("/api/trades", params={"min_amount": -5}).status_code == 400)
        check("400 bad page", c.get("/api/trades", params={"page": 0}).status_code == 400)

    print("\n" + ("ALL PASSED" if not failures else f"FAILURES: {failures}"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(run())
