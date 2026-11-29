import { Fragment, useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { Identity, OpsEvent, OpsReferral, OpsReferralPage } from "../types";

interface Props {
  identity: Identity | null;
}

function formatAge(minutes: number): string {
  if (minutes < 60) return `${minutes}m`;
  if (minutes < 24 * 60) return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
  return `${Math.floor(minutes / (24 * 60))}d`;
}

export default function OperationsDashboardPage({ identity }: Props) {
  const viewer = identity?.display_name ?? "Operations";
  const [referrals, setReferrals] = useState<OpsReferral[]>([]);
  const [total, setTotal] = useState(0);
  const [nextOffset, setNextOffset] = useState<number | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  // Timelines are fetched when a row is expanded, not shipped with every row.
  const [timelines, setTimelines] = useState<Record<number, OpsEvent[] | "error">>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [overrideAgent, setOverrideAgent] = useState("");
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    api
      .get<OpsReferralPage>("/api/ops/referrals/")
      .then((page) => {
        setReferrals(page.results);
        setTotal(page.count);
        setNextOffset(page.next_offset);
      })
      .catch((err) => {
        setError(
          err?.status === 403
            ? "Operations access required. Switch to an ops identity."
            : "Could not load referrals."
        );
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  function loadMore() {
    if (nextOffset === null) return;
    setLoadingMore(true);
    api
      .get<OpsReferralPage>(`/api/ops/referrals/?offset=${nextOffset}`)
      .then((page) => {
        setReferrals((prev) => [...prev, ...page.results]);
        setTotal(page.count);
        setNextOffset(page.next_offset);
      })
      .catch(() => setNotice("Could not load more referrals."))
      .finally(() => setLoadingMore(false));
  }

  function toggleTimeline(referralId: number) {
    if (expanded === referralId) {
      setExpanded(null);
      return;
    }
    setExpanded(referralId);
    fetchTimeline(referralId);
  }

  function fetchTimeline(referralId: number) {
    api
      .get<OpsEvent[]>(`/api/ops/referrals/${referralId}/events/`)
      .then((events) => setTimelines((prev) => ({ ...prev, [referralId]: events })))
      .catch(() => setTimelines((prev) => ({ ...prev, [referralId]: "error" })));
  }

  function submitOverride(referral: OpsReferral) {
    const agentId = overrideAgent.trim() === "" ? null : Number(overrideAgent);
    api
      .post(`/api/ops/referrals/${referral.id}/override/`, {
        agent_id: agentId,
        note: "manual override from dashboard",
      })
      .then(() => {
        setNotice(`Referral ${referral.external_id} overridden.`);
        setOverrideAgent("");
        load();
        fetchTimeline(referral.id); // show the new ops_override event
      })
      .catch(() => setNotice("Override failed."));
  }

  if (loading) {
    return <p className="state-note">Loading referrals…</p>;
  }
  if (error) {
    return (
      <div className="state-note error-banner">
        {error} <button onClick={load}>Retry</button>
      </div>
    );
  }
  if (referrals.length === 0) {
    return <p className="state-note">No referrals yet.</p>;
  }

  return (
    <section>
      <h2>Operations Dashboard</h2>
      <p className="subtitle">
        Monitoring as {viewer} · showing {referrals.length} of {total}, newest first
      </p>
      {notice && (
        <div className="toast" role="status">
          {notice}
        </div>
      )}
      <table className="ops-table">
        <thead>
          <tr>
            <th>Referral</th>
            <th>Customer</th>
            <th>Market</th>
            <th>Status</th>
            <th>Assigned agent</th>
            <th>Age</th>
            <th>Offers</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {referrals.map((r) => (
            <Fragment key={r.id}>
              <tr>
                <td>{r.external_id}</td>
                <td>{r.customer_name}</td>
                <td>
                  {r.state} {r.postal_code}
                </td>
                <td>
                  <span className={`status status-${r.status}`}>{r.status}</span>
                </td>
                <td>{r.assigned_agent?.name ?? "—"}</td>
                <td>{formatAge(r.age_minutes)}</td>
                <td>
                  {r.offers.map((o) => (
                    <span key={o.id} className={`chip chip-${o.status}`} title={o.agent}>
                      {o.agent.split(" ")[0]}: {o.status}
                    </span>
                  ))}
                </td>
                <td>
                  <button
                    className="link-btn"
                    onClick={() => toggleTimeline(r.id)}
                  >
                    {expanded === r.id ? "Hide" : "Timeline"}
                  </button>
                </td>
              </tr>
              {expanded === r.id && (
                <tr className="detail-row">
                  <td colSpan={8}>
                    <div className="timeline">
                      <h4>Event timeline</h4>
                      {timelines[r.id] === undefined && <p>Loading timeline…</p>}
                      {timelines[r.id] === "error" && <p>Could not load the timeline.</p>}
                      {Array.isArray(timelines[r.id]) && (
                        <ol>
                          {(timelines[r.id] as OpsEvent[]).map((e) => (
                            <li key={e.id}>
                              <code>{new Date(e.created_at).toLocaleString()}</code>{" "}
                              <strong>{e.event_type}</strong>
                              {e.actor && <> — {e.actor}</>}
                            </li>
                          ))}
                        </ol>
                      )}
                      <div className="override-box">
                        <label>
                          Reassign to agent id:{" "}
                          <input
                            value={overrideAgent}
                            onChange={(e) => setOverrideAgent(e.target.value)}
                            placeholder="blank to unassign"
                          />
                        </label>
                        <button onClick={() => submitOverride(r)}>Apply override</button>
                      </div>
                    </div>
                  </td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
      {nextOffset !== null && (
        <button className="load-more" onClick={loadMore} disabled={loadingMore}>
          {loadingMore ? "Loading…" : "Load more"}
        </button>
      )}
    </section>
  );
}
