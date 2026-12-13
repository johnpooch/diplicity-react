import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  CommitmentSquare,
  PaginatedPublicUserGameList,
  PublicUserGame,
  PublicUserProfile,
} from "@/api/generated/endpoints";
import { PlayerProfileContent } from "./PlayerProfileContent";

const square = (
  overrides: Partial<CommitmentSquare> = {}
): CommitmentSquare => ({
  anonymous: false,
  gameName: "Concert of Europe",
  submitted: 0,
  missed: 0,
  breakdown: [],
  points: 0,
  shade: "grey",
  ...overrides,
});

let profile: PublicUserProfile;
let queryClient: QueryClient;
const usersGamesList = vi.fn<() => Promise<PaginatedPublicUserGameList>>();

vi.mock("@/api/generated/endpoints", async importOriginal => ({
  ...(await importOriginal<typeof import("@/api/generated/endpoints")>()),
  useUsersRetrieveSuspense: () => ({ data: profile }),
  usersGamesList: () => usersGamesList(),
}));

const Wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <QueryClientProvider client={queryClient}>
    <MemoryRouter>{children}</MemoryRouter>
  </QueryClientProvider>
);

const game = (overrides: Partial<PublicUserGame> = {}): PublicUserGame => ({
  gameId: "concert-of-europe",
  gameName: "Concert of Europe",
  variantId: "classical",
  variantName: "Classical",
  nation: "England",
  participationStatus: "won",
  ratingChange: null,
  finishedAt: "2026-11-01T00:00:00Z",
  ...overrides,
});

const gamesPage = (results: PublicUserGame[]): PaginatedPublicUserGameList => ({
  count: results.length,
  next: null,
  previous: null,
  results,
});

const buildProfile = (
  overrides: Partial<PublicUserProfile> = {}
): PublicUserProfile => ({
  id: 1,
  name: "Jane Doe",
  picture: null,
  botKind: null,
  createdAt: "2025-01-15T00:00:00Z",
  totalGames: 15,
  activeGames: 3,
  commitmentTotal: 0,
  commitmentBand: "neutral",
  commitmentSquares: [],
  rating: null,
  marks: [],
  ...overrides,
});

const rowValue = (label: string) =>
  screen.getByText(label, { selector: "span" }).nextElementSibling?.textContent;

describe("PlayerProfileContent", () => {
  beforeAll(() => {
    globalThis.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
  });

  beforeEach(() => {
    profile = buildProfile();
    queryClient = new QueryClient();
    usersGamesList.mockResolvedValue(gamesPage([]));
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        observe() {}
        disconnect() {}
      }
    );
  });

  it("shows the profile and game counts", () => {
    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(
      screen.getByRole("heading", { name: "Jane Doe" })
    ).toBeInTheDocument();
    expect(screen.getByText(/Joined January 2025/)).toBeInTheDocument();
    expect(rowValue("Active")).toBe("3");
    expect(rowValue("Finished")).toBe("15");
  });

  it("shows a bot profile with its pill, robot avatar and games only", () => {
    profile = buildProfile({
      name: "Automaton 1",
      botKind: "basic",
      createdAt: null,
    });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(
      screen.getByRole("heading", { name: "Automaton 1" })
    ).toBeInTheDocument();
    expect(screen.getByText("Bot")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Robot" })).toBeInTheDocument();
    expect(screen.queryByText(/Joined/)).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Games" })).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Commitment" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Rating" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Conduct history" })
    ).not.toBeInTheDocument();
  });

  it("labels an inference bot as an AI bot", () => {
    profile = buildProfile({ name: "Claude", botKind: "ai", createdAt: null });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(screen.getByText("AI bot")).toBeInTheDocument();
  });

  it("summarises commitment across the player's games", () => {
    profile = buildProfile({
      commitmentTotal: 434,
      commitmentSquares: [
        square({ submitted: 98, missed: 1, points: 96, shade: "dark_green" }),
        square({
          submitted: 1,
          missed: 0,
          points: -9,
          shade: "red",
          breakdown: [
            { kind: "submitted", count: 1, points: 1 },
            { kind: "civil_disorder", count: 1, points: -10 },
          ],
        }),
      ],
    });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(rowValue("Commitment")).toBe("+434");
    expect(rowValue("Missed orders")).toBe("1%");
    expect(rowValue("Abandoned games")).toBe("1");
  });

  it("shows a negative total with a minus sign and no rate without phases", () => {
    profile = buildProfile({ commitmentTotal: -15 });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(rowValue("Commitment")).toBe("−15");
    expect(rowValue("Missed orders")).toBe("—");
  });

  it("shows the 48 most recent games in the grid", () => {
    profile = buildProfile({
      commitmentSquares: Array.from({ length: 50 }, (_, index) =>
        square({ gameName: `Game ${index}` })
      ),
    });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    const squares = screen.getAllByRole("img");
    expect(squares).toHaveLength(48);
    expect(squares[0]).toHaveAccessibleName("Game 2: 0");
    expect(squares[47]).toHaveAccessibleName("Game 49: 0");
  });

  it("breaks down a game's points when its square is tapped", async () => {
    profile = buildProfile({
      commitmentSquares: [
        square({
          submitted: 35,
          missed: 1,
          points: 33,
          shade: "dark_green",
          breakdown: [
            { kind: "submitted", count: 35, points: 35 },
            { kind: "nmr", count: 1, points: -2 },
          ],
        }),
      ],
    });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });
    await userEvent.click(
      screen.getByRole("button", {
        name: "Concert of Europe: Submitted 35 phases +35, Missed orders ×1 −2",
      })
    );

    const tooltip = within(await screen.findByRole("tooltip"));
    expect(tooltip.getByText("Submitted 35 phases")).toBeInTheDocument();
    expect(tooltip.getByText("Missed orders ×1")).toBeInTheDocument();
    expect(tooltip.getByText("Total")).toBeInTheDocument();
    expect(tooltip.getByText("+33")).toBeInTheDocument();
  });

  it("shows only the points of an anonymous game", async () => {
    profile = buildProfile({
      commitmentSquares: [
        square({
          anonymous: true,
          gameName: null,
          submitted: 5,
          points: 5,
          shade: "light_green",
          breakdown: [{ kind: "submitted", count: 5, points: 5 }],
        }),
      ],
    });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });
    await userEvent.click(
      screen.getByRole("button", { name: "Anonymous game: +5" })
    );

    const tooltip = within(await screen.findByRole("tooltip"));
    expect(tooltip.getByText("Anonymous game")).toBeInTheDocument();
    expect(tooltip.queryByText("Submitted 5 phases")).not.toBeInTheDocument();
    expect(tooltip.queryByText("Total")).not.toBeInTheDocument();
  });

  it("says the player has no ranked games", () => {
    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(screen.getByRole("heading", { name: "Rating" })).toBeInTheDocument();
    expect(screen.getByText("No ranked games yet")).toBeInTheDocument();
  });

  it("shows the rating, leaderboard position and ranked results", () => {
    profile = buildProfile({
      rating: { rating: 1562, rank: 12, won: 4, drew: 7, lost: 9 },
    });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(screen.queryByText("No ranked games yet")).not.toBeInTheDocument();
    expect(rowValue("Rating")).toBe("1,562");
    expect(rowValue("Leaderboard")).toBe("#12");
    expect(screen.getByRole("link", { name: /Leaderboard/ })).toHaveAttribute(
      "href",
      "/leaderboard"
    );
    expect(rowValue("Won")).toBe("4");
    expect(rowValue("Drew")).toBe("7");
    expect(rowValue("Lost")).toBe("9");
  });

  it("says an unestablished player is not ranked yet", () => {
    profile = buildProfile({
      rating: { rating: 1531, rank: null, won: 1, drew: 0, lost: 0 },
    });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(rowValue("Leaderboard")).toBe("Not ranked yet");
    expect(screen.queryByRole("link", { name: /Leaderboard/ })).not.toBeInTheDocument();
  });

  it("says there is no bad conduct when the player has no marks", () => {
    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(
      screen.getByRole("heading", { name: "Conduct history" })
    ).toBeInTheDocument();
    expect(screen.getByText("No bad conduct")).toBeInTheDocument();
  });

  it("lists each mark with its reason and date", () => {
    profile = buildProfile({
      marks: [
        { reason: "abuse_and_harassment", createdAt: "2026-11-01T12:00:00Z" },
        { reason: "other", createdAt: "2026-08-14T12:00:00Z" },
      ],
    });

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(screen.queryByText("No bad conduct")).not.toBeInTheDocument();
    expect(rowValue("Abuse and harassment")).toBe("Nov 1, 2026");
    expect(rowValue("Other conduct violation")).toBe("Aug 14, 2026");
  });

  it("lists completed games with their result and rating change, linking to each game", async () => {
    usersGamesList.mockResolvedValue(
      gamesPage([
        game({ ratingChange: 31 }),
        game({
          gameId: "long-war",
          gameName: "Long War",
          nation: "France",
          participationStatus: "playing",
          ratingChange: -12,
        }),
        game({
          gameId: "casual",
          gameName: "Casual",
          nation: "Italy",
          participationStatus: "eliminated",
        }),
      ])
    );

    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    await screen.findByRole("link", { name: /Concert of Europe/ });
    const links = screen
      .getAllByRole("link")
      .filter(link => link.getAttribute("href")?.startsWith("/game/"));
    expect(links.map(link => link.getAttribute("href"))).toEqual([
      "/game/concert-of-europe",
      "/game/long-war",
      "/game/casual",
    ]);
    expect(links[0]).toHaveTextContent("Concert of Europe");
    expect(links[0]).toHaveTextContent("Classical · England · Won");
    expect(links[0]).toHaveTextContent("+31");
    expect(links[1]).toHaveTextContent("Classical · France · Survived");
    expect(links[1]).toHaveTextContent("−12");
    expect(links[2]).toHaveTextContent("Classical · Italy · Eliminated");
    expect(links[2]).not.toHaveTextContent(/[+−]\d/);
  });

  it("says the player has no completed games", async () => {
    render(<PlayerProfileContent userId={1} />, { wrapper: Wrapper });

    expect(
      await screen.findByText("No completed games yet")
    ).toBeInTheDocument();
  });
});
