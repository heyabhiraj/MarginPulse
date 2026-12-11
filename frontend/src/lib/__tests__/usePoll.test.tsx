import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { usePoll } from "../usePoll";

function Probe({ fn, interval, enabled }: { fn: () => Promise<number>; interval: number; enabled?: boolean }) {
  const poll = usePoll(fn, interval, enabled);
  return (
    <>
      <p>{poll.loading ? "loading" : String(poll.data)}</p>
      <button type="button" onClick={poll.refresh}>
        Refresh
      </button>
    </>
  );
}

const advance = async (ms: number) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
};

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("usePoll", () => {
  it("doesn't call while disabled and starts as soon as it's enabled", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const fn = vi.fn(async () => 1);
    const { rerender } = render(<Probe fn={fn} interval={3000} enabled={false} />);
    await advance(10_000);
    expect(fn).not.toHaveBeenCalled();

    rerender(<Probe fn={fn} interval={3000} enabled />);
    await advance(0);
    expect(fn).toHaveBeenCalledTimes(1);
    await advance(3000);
    expect(fn).toHaveBeenCalledTimes(2);

    rerender(<Probe fn={fn} interval={3000} enabled={false} />);
    await advance(10_000);
    expect(fn).toHaveBeenCalledTimes(2);
  });

  it("ignores refresh() and a tab becoming visible while disabled", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const fn = vi.fn(async () => 1);
    render(<Probe fn={fn} interval={3000} enabled={false} />);
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    document.dispatchEvent(new Event("visibilitychange"));
    await advance(10_000);
    expect(fn).not.toHaveBeenCalled();
    expect(screen.getByText("loading")).toBeTruthy();
  });

  it("applies a new interval to the wait already scheduled", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const fn = vi.fn(async () => 1);
    const { rerender } = render(<Probe fn={fn} interval={3000} />);
    await advance(0);
    expect(fn).toHaveBeenCalledTimes(1);

    rerender(<Probe fn={fn} interval={30_000} />);
    await advance(9000);
    expect(fn).toHaveBeenCalledTimes(1);
    await advance(21_000);
    expect(fn).toHaveBeenCalledTimes(2);
  });
});
