import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AgentQueuePage from "../pages/AgentQueuePage";
import type { Identity } from "../types";
import { makeOffer, stubFetch } from "./fixtures";

const carol: Identity = {
  username: "agent.carol",
  token: "tok-agent.carol",
  role: "agent",
  display_name: "Carol Fixture",
};

afterEach(() => {
  vi.unstubAllGlobals();
});

test("renders the agent's open offers", async () => {
  vi.stubGlobal("fetch", stubFetch({ "/api/offers/mine/": { body: [makeOffer()] } }));

  render(<AgentQueuePage identity={carol} />);

  expect(await screen.findByText("Casey Example")).toBeInTheDocument();
  expect(screen.getByText("CO 80202")).toBeInTheDocument();
  expect(screen.getByText("$550k")).toBeInTheDocument();
  expect(screen.getByText(/Hot — ready now/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /claim referral/i })).toBeInTheDocument();
});

test("shows an empty state when there are no offers", async () => {
  vi.stubGlobal("fetch", stubFetch({ "/api/offers/mine/": { body: [] } }));

  render(<AgentQueuePage identity={carol} />);

  expect(await screen.findByText(/no open offers right now/i)).toBeInTheDocument();
});

test("claiming an offer calls the claim endpoint", async () => {
  const fetchMock = stubFetch({
    "/api/offers/mine/": { body: [makeOffer()] },
    "/api/offers/1/claim/": { body: { status: "claimed", claim_id: 1, referral_id: 11 } },
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<AgentQueuePage identity={carol} />);
  await userEvent.click(await screen.findByRole("button", { name: /claim referral/i }));

  await waitFor(() => {
    const calls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(calls).toContain("/api/offers/1/claim/");
  });
  expect(screen.queryByText("Casey Example")).not.toBeInTheDocument();
});

test("shows an error state when the queue cannot load", async () => {
  vi.stubGlobal(
    "fetch",
    stubFetch({ "/api/offers/mine/": { status: 500, body: { detail: "boom" } } })
  );

  render(<AgentQueuePage identity={carol} />);

  expect(await screen.findByText(/could not load your queue/i)).toBeInTheDocument();
});

// --- Report 5: the agent must only see "claimed" when the server agrees ---

function stubWithClaimResponse(status: number, body: unknown) {
  return stubFetch({
    "/api/offers/mine/": { body: [makeOffer()] },
    "/api/offers/1/claim/": { status, body },
  });
}

test("does not announce success until the server confirms the claim", async () => {
  let resolveClaim!: (r: Response) => void;
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.startsWith("/api/offers/1/claim/")) {
      return new Promise<Response>((resolve) => (resolveClaim = resolve));
    }
    return new Response(JSON.stringify([makeOffer()]), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<AgentQueuePage identity={carol} />);
  await userEvent.click(await screen.findByRole("button", { name: /claim referral/i }));

  // Request in flight: no success message, card still visible.
  expect(screen.queryByText(/claimed/i)).not.toBeInTheDocument();
  expect(screen.getByText("Casey Example")).toBeInTheDocument();

  resolveClaim(
    new Response(
      JSON.stringify({ status: "claimed", claim_id: 1, referral_id: 11, notification_sent: true }),
      { status: 200 }
    )
  );
  expect(await screen.findByText(/claimed — nice work/i)).toBeInTheDocument();
  expect(screen.queryByText("Casey Example")).not.toBeInTheDocument();
});

test("tells the agent when another agent claimed the referral first", async () => {
  vi.stubGlobal(
    "fetch",
    stubWithClaimResponse(409, {
      detail: "This referral has already been claimed.",
      code: "already_claimed",
    })
  );

  render(<AgentQueuePage identity={carol} />);
  await userEvent.click(await screen.findByRole("button", { name: /claim referral/i }));

  expect(await screen.findByText(/another agent claimed/i)).toBeInTheDocument();
  expect(screen.queryByText(/nice work/i)).not.toBeInTheDocument();
  // The referral is not theirs, so it leaves the queue.
  expect(screen.queryByText("Casey Example")).not.toBeInTheDocument();
});

test("keeps the offer in the queue when the claim fails unexpectedly", async () => {
  vi.stubGlobal("fetch", stubWithClaimResponse(500, null));

  render(<AgentQueuePage identity={carol} />);
  await userEvent.click(await screen.findByRole("button", { name: /claim referral/i }));

  expect(await screen.findByText(/was not claimed/i)).toBeInTheDocument();
  expect(screen.queryByText(/nice work/i)).not.toBeInTheDocument();
  // Nothing was saved server-side, so the agent can retry.
  expect(screen.getByText("Casey Example")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /claim referral/i })).toBeEnabled();
});

test("warns the agent when the claim succeeded but the customer was not notified", async () => {
  vi.stubGlobal(
    "fetch",
    stubWithClaimResponse(200, {
      status: "claimed",
      claim_id: 1,
      referral_id: 11,
      notification_sent: false,
      warning: "Please contact them directly.",
    })
  );

  render(<AgentQueuePage identity={carol} />);
  await userEvent.click(await screen.findByRole("button", { name: /claim referral/i }));

  expect(await screen.findByText(/please contact them directly/i)).toBeInTheDocument();
  expect(screen.queryByText("Casey Example")).not.toBeInTheDocument();
});
