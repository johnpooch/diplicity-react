import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it } from "vitest";
import { deepLinkStorage } from "@/deepLink";
import { DeleteAccountInfo } from "./DeleteAccountInfo";

describe("DeleteAccountInfo", () => {
  afterEach(() => {
    deepLinkStorage.consumePendingPath();
  });

  it("sends the visitor to log in and then to the delete account flow", async () => {
    render(
      <MemoryRouter initialEntries={["/delete-account"]}>
        <Routes>
          <Route path="/delete-account" element={<DeleteAccountInfo />} />
          <Route path="/" element={<p>Login</p>} />
        </Routes>
      </MemoryRouter>
    );

    await userEvent.click(
      screen.getByRole("button", { name: "Log in to delete your account" })
    );

    expect(deepLinkStorage.getPendingPath()).toBe("/delete-account");
    expect(screen.getByText("Login")).toBeInTheDocument();
  });
});
