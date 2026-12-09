import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AxiosError, AxiosHeaders } from "axios";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";
import { VariantEdit } from "./VariantCreate";

const update = vi.fn();

vi.mock("@/api/generated/endpoints", async importOriginal => ({
  ...(await importOriginal<typeof import("@/api/generated/endpoints")>()),
  useUserRetrieveSuspense: () => ({ data: { name: "Owner", picture: null } }),
  useVariantsRetrieveSuspense: () => ({
    data: { id: "1-my-draft", name: "My Draft", canEdit: true, nations: [] },
  }),
  useVariantsUpdate: () => ({ mutateAsync: update, isPending: false }),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

describe("VariantEdit", () => {
  it("explains why a draft that other players' games use cannot be replaced", async () => {
    update.mockRejectedValue(
      new AxiosError("Forbidden", "ERR_BAD_REQUEST", undefined, undefined, {
        status: 403,
        statusText: "Forbidden",
        data: { code: "variant_has_games" },
        headers: {},
        config: { headers: new AxiosHeaders() },
      })
    );
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <VariantEdit variantId="1-my-draft" />
        </MemoryRouter>
      </QueryClientProvider>
    );

    await userEvent.upload(
      await screen.findByLabelText("DVAR file (JSON)"),
      new File(["{}"], "draft.dvar.json", { type: "application/json" })
    );
    await userEvent.upload(
      screen.getByLabelText("DSVG file (SVG)"),
      new File(["<svg/>"], "draft.svg", { type: "image/svg+xml" })
    );
    await userEvent.click(screen.getByRole("button", { name: "Replace files" }));

    expect(
      await screen.findByText(
        "Games with other players use this variant, so its files can't be replaced. Upload it under a new id instead.",
        { exact: false }
      )
    ).toBeInTheDocument();
  });
});
