import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { createMemoryRouter, matchRoutes, RouterProvider } from "react-router";
import {
  createAuthenticatedRoutes,
  createUnauthenticatedRoutes,
} from "./Router";

describe("Router", () => {
  it("is ready on launch for a logged-in user without waiting on a loader", () => {
    const router = createMemoryRouter(createAuthenticatedRoutes(), {
      initialEntries: ["/"],
    });
    expect(router.state.initialized).toBe(true);
    router.dispose();
  });

  it("is ready on launch for a logged-out user without waiting on a loader", () => {
    const router = createMemoryRouter(createUnauthenticatedRoutes(), {
      initialEntries: ["/"],
    });
    expect(router.state.initialized).toBe(true);
    router.dispose();
  });

  it("shows a logged-out visitor how to delete an account", async () => {
    const router = createMemoryRouter(createUnauthenticatedRoutes(), {
      initialEntries: ["/delete-account"],
    });
    render(<RouterProvider router={router} />);

    expect(
      await screen.findByRole("heading", {
        name: "Delete your Diplicity account",
      })
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/delete-account");
    router.dispose();
  });

  it("keeps the delete account flow inside the logged-in app", () => {
    const matches = matchRoutes(createAuthenticatedRoutes(), "/delete-account");
    expect(matches?.[0].route.id).toBe("root");
    expect(matches?.at(-1)?.route.path).toBe("delete-account");
  });
});
