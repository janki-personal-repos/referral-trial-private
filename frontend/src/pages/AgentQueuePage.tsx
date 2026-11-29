import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import OfferCard from "../components/OfferCard";
import type { ClaimResponse, Identity, Offer } from "../types";

interface Props {
  identity: Identity | null;
}

interface Toast {
  tone: "success" | "warning" | "error";
  text: string;
}

export default function AgentQueuePage({ identity }: Props) {
  const [offers, setOffers] = useState<Offer[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<Toast | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    api
      .get<Offer[]>("/api/offers/mine/")
      .then((data) => {
        // Hide referrals this agent shouldn't work.
        setOffers(data.filter((o) => o.eligibility_snapshot?.eligible !== false));
      })
      .catch((err) => {
        setError(
          err?.status === 403
            ? "This account does not have an agent queue."
            : "Could not load your queue."
        );
      })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const removeOffer = (offer: Offer) =>
    setOffers((prev) => prev.filter((o) => o.id !== offer.id));

  function claim(offer: Offer) {
    // Only report what the server confirmed: no optimistic success.
    const ref = offer.referral.external_id;
    setBusy(true);
    setToast(null);
    api
      .post<ClaimResponse>(`/api/offers/${offer.id}/claim/`)
      .then((result) => {
        removeOffer(offer);
        if (result.notification_sent === false) {
          setToast({
            tone: "warning",
            text: `Referral ${ref} is yours. ${result.warning ?? "The customer was not notified."}`,
          });
        } else {
          setToast({ tone: "success", text: `Referral ${ref} claimed — nice work!` });
        }
      })
      .catch((err) => {
        const code = err instanceof ApiError ? err.body?.code : undefined;
        if (code === "already_claimed") {
          removeOffer(offer);
          setToast({ tone: "error", text: `Another agent claimed ${ref} first.` });
        } else if (code === "offer_expired" || code === "offer_not_open") {
          removeOffer(offer);
          setToast({ tone: "error", text: `${ref} is no longer available: ${err.body.detail}` });
        } else if (!(err instanceof ApiError)) {
          // Network failure: the claim may or may not have landed. Re-sync with
          // the server instead of guessing.
          setToast({
            tone: "error",
            text: `Could not confirm the claim on ${ref}. Refreshing your queue…`,
          });
          load();
        } else {
          // Server error: the claim transaction rolls back, so the card stays for a retry.
          setToast({ tone: "error", text: `${ref} was not claimed. Please try again.` });
        }
      })
      .finally(() => setBusy(false));
  }

  function decline(offer: Offer) {
    setBusy(true);
    api
      .post(`/api/offers/${offer.id}/decline/`)
      .then(() => {
        setOffers((prev) => prev.filter((o) => o.id !== offer.id));
        setToast({ tone: "success", text: `Passed on ${offer.referral.external_id}.` });
      })
      .catch(() => setToast({ tone: "error", text: "Something went wrong. Please try again." }))
      .finally(() => setBusy(false));
  }

  if (loading) {
    return <p className="state-note">Loading your queue…</p>;
  }
  if (error) {
    return (
      <div className="state-note error-banner">
        {error} <button onClick={load}>Retry</button>
      </div>
    );
  }

  return (
    <section>
      <h2>Referal Queue</h2>
      <p className="subtitle">Offers for {identity?.display_name ?? "you"}</p>
      {toast && (
        <div className={`toast toast-${toast.tone}`} role="status">
          {toast.text}
        </div>
      )}
      {offers.length === 0 ? (
        <p className="state-note">
          No open offers right now. New referrals appear here automatically.
        </p>
      ) : (
        <div className="offer-grid">
          {offers.map((offer) => (
            <OfferCard
              key={offer.id}
              offer={offer}
              onClaim={claim}
              onDecline={decline}
              busy={busy}
            />
          ))}
        </div>
      )}
    </section>
  );
}
