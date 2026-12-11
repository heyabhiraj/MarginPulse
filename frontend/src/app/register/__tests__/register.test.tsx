import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/register",
  useRouter: () => ({ push, replace: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
}));

import DashboardLayout from "../../dashboard/layout";
import RegisterPage from "../page";

type Reply = { status?: number; body: unknown };

function mockApi(routes: Record<string, Reply>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const key = `${(init?.method ?? "GET").toUpperCase()} ${String(input).replace(/\?.*$/, "")}`;
    const reply = routes[key] ?? { status: 404, body: { detail: "Not Found" } };
    const status = reply.status ?? 200;
    return { ok: status < 400, status, headers: new Headers(), json: async () => reply.body };
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const REGISTER = "POST /api/v1/auth/register";

function fill(password: string) {
  fireEvent.change(screen.getByLabelText("Company name"), { target: { value: "Acme AI" } });
  fireEvent.change(screen.getByLabelText("Work email"), { target: { value: "ceo@acme.example" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: password } });
}

afterEach(() => {
  cleanup();
  push.mockClear();
  vi.unstubAllGlobals();
});

describe("Register", () => {
  it("shows the heading, the password hint and the way back to sign-in", () => {
    mockApi({});
    render(<RegisterPage />);
    expect(screen.getByRole("heading", { name: "Create your workspace" })).toBeTruthy();
    expect(screen.getByText("At least 10 characters")).toBeTruthy();
    const back = screen.getByRole("link", { name: "Already have an account? Sign in" });
    expect(back.getAttribute("href")).toBe("/dashboard");
  });

  it("rejects a 9-character password before any request", async () => {
    const fetchMock = mockApi({});
    render(<RegisterPage />);
    fill("123456789");
    fireEvent.click(screen.getByRole("button", { name: /CREATE WORKSPACE/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("Use at least 10 characters.");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });

  it("POSTs the company, email and password, then goes to onboarding", async () => {
    const fetchMock = mockApi({
      [REGISTER]: { body: { user: { email: "ceo@acme.example", customer_id: "t1", role: "finance_admin" } } },
    });
    render(<RegisterPage />);
    fill("correct horse battery");
    fireEvent.click(screen.getByRole("button", { name: /CREATE WORKSPACE/ }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/dashboard/onboarding"));
    const [, init] = fetchMock.mock.calls[0];
    expect(JSON.parse(String(init?.body))).toEqual({
      company_name: "Acme AI",
      email: "ceo@acme.example",
      password: "correct horse battery",
    });
  });

  it("says so inline when the email is already registered (409)", async () => {
    mockApi({ [REGISTER]: { status: 409, body: { error: { code: "conflict", message: "Email already registered" } } } });
    render(<RegisterPage />);
    fill("correct horse battery");
    fireEvent.click(screen.getByRole("button", { name: /CREATE WORKSPACE/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("An account with this email already exists.");
    expect(push).not.toHaveBeenCalled();
  });

  it("maps a 429 to a friendly wait message", async () => {
    mockApi({ [REGISTER]: { status: 429, body: { error: { code: "rate_limited", message: "Request limit exceeded" } } } });
    render(<RegisterPage />);
    fill("correct horse battery");
    fireEvent.click(screen.getByRole("button", { name: /CREATE WORKSPACE/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("Too many attempts. Wait a minute and try again.");
  });

  it("shows another server error's own message inline", async () => {
    mockApi({ [REGISTER]: { status: 422, body: { error: { code: "validation_error", message: "Enter a valid email address" } } } });
    render(<RegisterPage />);
    fill("correct horse battery");
    fireEvent.click(screen.getByRole("button", { name: /CREATE WORKSPACE/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("Enter a valid email address");
  });
});

describe("Sign-in", () => {
  it("links to the register page", async () => {
    mockApi({ "GET /api/v1/auth/me": { status: 401, body: { detail: "Not authenticated" } } });
    render(
      <DashboardLayout>
        <div />
      </DashboardLayout>,
    );
    await act(async () => {
      for (let i = 0; i < 10; i++) await Promise.resolve();
    });
    const link = await screen.findByRole("link", { name: "New company? Create a workspace" });
    expect(link.getAttribute("href")).toBe("/register");
  });
});
