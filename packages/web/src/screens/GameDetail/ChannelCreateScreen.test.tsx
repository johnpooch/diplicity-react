import { render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router";
import { describe, expect, it, vi } from "vitest";
import type { GameRetrieve } from "@/api/generated/endpoints";
import { ChannelCreateScreen } from "./ChannelCreateScreen";

const game = {
  id: "g1",
  variantId: "classical",
  members: [
    { id: 1, isCurrentUser: true, nation: "England", name: "Alice", isBot: false, botKind: null },
    { id: 2, isCurrentUser: false, nation: "France", name: "Bob", isBot: false, botKind: null },
    { id: 3, isCurrentUser: false, nation: "Italy", name: "Automaton 1", isBot: true, botKind: "basic" },
  ],
} as unknown as GameRetrieve;

vi.mock("@/api/generated/endpoints", async importOriginal => ({
  ...(await importOriginal<typeof import("@/api/generated/endpoints")>()),
  useGameRetrieveSuspense: () => ({ data: game }),
  useGamesChannelsCreateCreate: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock("@/hooks/useGameVariant", () => ({
  useGameVariant: () => ({ nations: [] }),
}));

vi.mock("@/hooks/use-platform", () => ({ useIsDesktopWeb: () => false }));

vi.mock("@/hooks/use-mobile", () => ({ useIsMobile: () => false }));

const renderScreen = () =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={["/game/g1/phase/7/chat/channel/create"]}>
        <Routes>
          <Route
            path="/game/:gameId/phase/:phaseId/chat/channel/create"
            element={<ChannelCreateScreen />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );

const rowFor = (nation: string) =>
  screen
    .getByRole("checkbox", { name: `Select ${nation}` })
    .closest("label") as HTMLElement;

describe("ChannelCreateScreen", () => {
  it("marks a bot member with a Bot pill and a robot avatar", async () => {
    renderScreen();

    await screen.findByText("Italy");
    const bot = within(rowFor("Italy"));
    expect(bot.getByText("Bot")).toBeInTheDocument();
    expect(bot.getByRole("img", { name: "Robot" })).toBeInTheDocument();
    const human = within(rowFor("France"));
    expect(human.queryByText("Bot")).not.toBeInTheDocument();
    expect(human.queryByRole("img", { name: "Robot" })).not.toBeInTheDocument();
  });
});
