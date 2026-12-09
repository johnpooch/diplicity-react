import { render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PhaseStepperTitle } from "./PhaseStepper";

const useGameRetrieveSuspense = vi.fn();

vi.mock("@/api/generated/endpoints", async importOriginal => ({
  ...(await importOriginal<typeof import("@/api/generated/endpoints")>()),
  useGameRetrieveSuspense: (...args: unknown[]) =>
    useGameRetrieveSuspense(...args),
  useGamePhaseRetrieveSuspense: () => ({ data: { name: "Spring 1901" } }),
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
