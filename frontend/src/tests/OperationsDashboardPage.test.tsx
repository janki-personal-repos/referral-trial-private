import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OperationsDashboardPage from "../pages/OperationsDashboardPage";
import type { Identity } from "../types";
import { makeOpsPage, makeOpsReferral, OPS_EVENTS, stubFetch } from "./fixtures";

const riley: Identity = {
  username: "ops.riley",
  token: "tok-ops.riley",
  role: "ops",
  display_name: "Riley Ops",
};

afterEach(() => {
  vi.unstubAllGlobals();
});

test("renders referral rows for operations", async () => {
  vi.stubGlobal(
    "fetch",
    stubFetch({ "/api/ops/referrals/": { body: makeOpsPage([makeOpsReferral()]) } })
  );

  render(<OperationsDashboardPage identity={riley} />);

  expect(await screen.findByText("lead-00099")).toBeInTheDocument();
  expect(screen.getByText("Jordan Sample")).toBeInTheDocument();
  expect(screen.getByText("offered")).toBeInTheDocument();
  expect(screen.getByText(/Carol: pending/)).toBeInTheDocument();
});

test("loads the event timeline on demand", async () => {
  const fetchMock = stubFetch({
    // More specific route first: stubFetch matches by prefix.
    "/api/ops/referrals/21/events/": { body: OPS_EVENTS },
    "/api/ops/referrals/": { body: makeOpsPage([makeOpsReferral()]) },
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<OperationsDashboardPage identity={riley} />);
  await userEvent.click(await screen.findByRole("button", { name: /timeline/i }));

  expect(await screen.findByText("referral_received")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /apply override/i })).toBeInTheDocument();
  const calls = fetchMock.mock.calls.map((c) => String(c[0]));
  expect(calls).toContain("/api/ops/referrals/21/events/");
});

test("loads more referrals page by page", async () => {
  const first = makeOpsReferral({ id: 1, external_id: "lead-new" });
  const second = makeOpsReferral({ id: 2, external_id: "lead-old" });
  const fetchMock = stubFetch({
    "/api/ops/referrals/?offset=50": {
      body: makeOpsPage([second], { count: 51, offset: 50, next_offset: null }),
    },
    "/api/ops/referrals/": { body: makeOpsPage([first], { count: 51, next_offset: 50 }) },
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<OperationsDashboardPage identity={riley} />);
  expect(await screen.findByText("lead-new")).toBeInTheDocument();
  expect(screen.getByText(/showing 1 of 51/i)).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: /load more/i }));

  expect(await screen.findByText("lead-old")).toBeInTheDocument();
  expect(screen.getByText("lead-new")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /load more/i })).not.toBeInTheDocument();
});

test("shows access error for non-ops identities", async () => {
  vi.stubGlobal(
    "fetch",
    stubFetch({ "/api/ops/referrals/": { status: 403, body: { detail: "forbidden" } } })
  );

  render(<OperationsDashboardPage identity={riley} />);

  expect(await screen.findByText(/operations access required/i)).toBeInTheDocument();
});

test("refreshes the open timeline after an override", async () => {
  let events = OPS_EVENTS;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/override/") && init?.method === "POST") {
      events = [...OPS_EVENTS, { ...OPS_EVENTS[0], id: 8, event_type: "ops_override" }];
      return new Response(JSON.stringify({ status: "overridden" }), { status: 200 });
    }
    if (url.startsWith("/api/ops/referrals/21/events/")) {
      return new Response(JSON.stringify(events), { status: 200 });
    }
    return new Response(JSON.stringify(makeOpsPage([makeOpsReferral()])), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<OperationsDashboardPage identity={riley} />);
  await userEvent.click(await screen.findByRole("button", { name: /timeline/i }));
  expect(await screen.findByText("referral_received")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: /apply override/i }));

  expect(await screen.findByText("ops_override")).toBeInTheDocument();
});
