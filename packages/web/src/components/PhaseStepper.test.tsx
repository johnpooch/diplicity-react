import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { PhaseStepperStatus, PhaseStepperTitle } from "./PhaseStepper";

const useGameRetrieveSuspense = vi.fn();
const useGamePhaseRetrieveSuspense = vi.fn();

vi.mock("@/api/generated/endpoints", async importOriginal => ({
  ...(await importOriginal<typeof import("@/api/generated/endpoints")>()),
  useGameRetrieveSuspense: (...args: unknown[]) =>
    useGameRetrieveSuspense(...args),
  useGamePhaseRetrieveSuspense: (...args: unknown[]) =>
    useGamePhaseRetrieveSuspense(...args),
  useGamePhasesListSuspense: () => ({ data: [] }),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn() } }));

const game = (currentPhaseId: number) => ({
  data: { id: "abc", sandbox: false, currentPhaseId },
});

const renderTitleAt = (initialEntry: string) => {
  const tree = () => (
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route
          path="/game/:gameId/phase/:phaseId/*"
          element={<PhaseStepperTitle />}
        />
      </Routes>
    </MemoryRouter>
  );
  const { rerender } = render(tree());
  return () => rerender(tree());
};

describe("PhaseStepperTitle new phase toast", () => {
  beforeEach(() => {
    vi.mocked(toast.success).mockClear();
    useGamePhaseRetrieveSuspense.mockReturnValue({
      data: { name: "Spring 1901" },
    });
  });

  it("offers no jump to a player viewing the phase that resolved", () => {
    useGameRetrieveSuspense.mockReturnValue(game(1));
    const rerender = renderTitleAt("/game/abc/phase/1");

    useGameRetrieveSuspense.mockReturnValue(game(2));
    rerender();

    expect(toast.success).toHaveBeenCalledWith("A new phase has started", {
      duration: 10000,
    });
  });

  it("offers a jump to a player left on an older phase", () => {
    useGameRetrieveSuspense.mockReturnValue(game(3));
    const rerender = renderTitleAt("/game/abc/phase/1");

    useGameRetrieveSuspense.mockReturnValue(game(4));
    rerender();

    expect(toast.success).toHaveBeenCalledWith("A new phase has started", {
      duration: 10000,
      action: expect.objectContaining({ label: "Jump to newest" }),
    });
  });
});

const currentPhase = {
  id: 2,
  status: "active",
  scheduledResolution: "2026-12-10T12:00:00Z",
  remainingTime: 2 * 3600 + 5 * 60,
};

const resolvedPhase = {
  id: 1,
  status: "completed",
  scheduledResolution: null,
  remainingTime: 0,
};

const renderStatus = (phaseId: number, current: object = currentPhase) => {
  const phases: Record<number, object> = { 1: resolvedPhase, 2: current };
  useGamePhaseRetrieveSuspense.mockImplementation(
    (_gameId: string, id: number) => ({ data: phases[id] })
  );
  return render(
    <TooltipProvider>
      <MemoryRouter initialEntries={[`/game/abc/phase/${phaseId}`]}>
        <Routes>
          <Route
            path="/game/:gameId/phase/:phaseId"
            element={<PhaseStepperStatus />}
          />
        </Routes>
      </MemoryRouter>
    </TooltipProvider>
  );
};

describe("PhaseStepperStatus", () => {
  beforeEach(() => {
    useGameRetrieveSuspense.mockReturnValue({
      data: { isPaused: false, currentPhaseId: 2 },
    });
  });

  it("shows the countdown on the current phase", () => {
    renderStatus(2);

    expect(screen.getByText("2h 5m remaining")).toBeInTheDocument();
    expect(screen.queryByText("Resolved")).not.toBeInTheDocument();
  });

  it("shows a resolved phase as resolved with the current phase's countdown", () => {
    renderStatus(1);

    expect(screen.getByText("Resolved")).toBeInTheDocument();
    expect(screen.getByText("2h 5m remaining")).toBeInTheDocument();
  });

  it("shows no countdown when the current phase has no scheduled resolution", () => {
    renderStatus(1, { ...currentPhase, scheduledResolution: null });

    expect(screen.getByText("Resolved")).toBeInTheDocument();
    expect(screen.queryByText(/remaining/)).not.toBeInTheDocument();
  });

  it("shows paused in place of the countdown on a resolved phase", () => {
    useGameRetrieveSuspense.mockReturnValue({
      data: { isPaused: true, currentPhaseId: 2 },
    });
    renderStatus(1);

    expect(screen.getByText("Resolved")).toBeInTheDocument();
    expect(screen.getByText("Paused")).toBeInTheDocument();
    expect(screen.queryByText(/remaining/)).not.toBeInTheDocument();
  });
});
