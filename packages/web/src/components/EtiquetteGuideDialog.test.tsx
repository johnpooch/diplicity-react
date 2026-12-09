import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  getUserRetrieveQueryKey,
  type UserProfile,
} from "@/api/generated/endpoints";
import { EtiquetteGuideDialog } from "./EtiquetteGuideDialog";

const updateProfile = vi.fn();
const userProfile = vi.fn();
let isPending: boolean;

const profile: UserProfile = {
  id: 1,
  userId: 7,
  name: "Jane Doe",
  picture: null,
  email: "jane@example.com",
  canCreateBotGames: false,
  isModerator: false,
  canCreateCommittedGame: false,
  etiquetteGuideSeen: false,
};

vi.mock("@/api/generated/endpoints", async importOriginal => ({
  ...(await importOriginal<typeof import("@/api/generated/endpoints")>()),
  useUserRetrieveSuspense: () => ({ data: userProfile() }),
  useUserUpdatePartialUpdate: () => ({ mutateAsync: updateProfile, isPending }),
}));

const renderDialog = (queryClient = new QueryClient()) =>
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <EtiquetteGuideDialog />
      </MemoryRouter>
    </QueryClientProvider>
  );

describe("EtiquetteGuideDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    isPending = false;
    userProfile.mockReturnValue(profile);
    updateProfile.mockResolvedValue({ ...profile, etiquetteGuideSeen: true });
  });

  it("shows the guide to an account that has not seen it", () => {
    renderDialog();

    expect(
      screen.getByRole("alertdialog", { name: "Before you play" })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Code of Conduct" })
    ).toHaveAttribute("href", "/code-of-conduct");
  });

  it("stays hidden once the account has seen it", () => {
    userProfile.mockReturnValue({ ...profile, etiquetteGuideSeen: true });
    renderDialog();

    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("records the guide as seen on the account when dismissed", async () => {
    const queryClient = new QueryClient();
    renderDialog(queryClient);

    await userEvent.click(screen.getByRole("button", { name: "Got it" }));

    expect(updateProfile).toHaveBeenCalledWith({
      data: { etiquetteGuideSeen: true },
    });
    await waitFor(() =>
      expect(
        queryClient.getQueryData<UserProfile>(getUserRetrieveQueryKey())
      ).toMatchObject({ etiquetteGuideSeen: true })
    );
  });

  it("disables dismissing while the save is in flight", () => {
    isPending = true;
    renderDialog();

    expect(screen.getByRole("button", { name: "Got it" })).toBeDisabled();
  });
});
