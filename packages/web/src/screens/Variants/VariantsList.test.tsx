import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AxiosError, AxiosHeaders } from "axios";
import { MemoryRouter } from "react-router";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { VariantsList } from "./VariantsList";

const destroy = vi.fn();

vi.mock("@/api/generated/endpoints", async importOriginal => ({
  ...(await importOriginal<typeof import("@/api/generated/endpoints")>()),
  useUserRetrieveSuspense: () => ({ data: { name: "Owner", picture: null } }),
  useVariantsListSuspense: () => ({ data: [] }),
  useVariantsMineListSuspense: () => ({
    data: [
      {
        id: "1-my-draft",
        name: "My Draft",
        status: "draft",
        canEdit: true,
        svgUrl: null,
      },
    ],
  }),
  useVariantsDestroy: () => ({ mutateAsync: destroy, isPending: false }),
  useSandboxGameCreate: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const refusal = (code: string) =>
  new AxiosError("Forbidden", "ERR_BAD_REQUEST", undefined, undefined, {
    status: 403,
    statusText: "Forbidden",
    data: { code },
    headers: {},
    config: { headers: new AxiosHeaders() },
  });

const deleteDraft = async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <VariantsList />
      </MemoryRouter>
    </QueryClientProvider>
  );
  await userEvent.click(await screen.findByRole("button", { name: "Delete" }));
  await userEvent.click(
    within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete" })
  );
};

describe("VariantsList", () => {
  beforeEach(() => {
    destroy.mockReset();
    vi.mocked(toast.error).mockReset();
  });

  it("explains why a draft that other players' games use cannot be deleted", async () => {
    destroy.mockRejectedValue(refusal("variant_has_games"));

    await deleteDraft();

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        "Games with other players use this variant, so it can't be deleted."
      )
    );
  });
});
