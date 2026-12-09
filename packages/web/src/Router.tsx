import React, { Suspense } from "react";
import {
  createBrowserRouter,
  Outlet,
  RouterProvider,
  redirect,
  useLocation,
  useRouteError,
  type RouteObject,
} from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { Login } from "./screens/Login";
import { Register } from "./screens/Register";
import { CheckEmail } from "./screens/CheckEmail";
import { ForgotPassword } from "./screens/ForgotPassword";
import { VerifyEmail } from "./screens/VerifyEmail";
import { ResetPassword } from "./screens/ResetPassword";
import { CodeOfConduct } from "./screens/CodeOfConduct";
import { DeleteAccountInfo } from "./screens/DeleteAccountInfo";
import {
  Blog,
  GameDetail,
  Home,
  Moderation,
  Tutorial,
  Variants,
} from "./screens";
import { ErrorFallbackUI } from "./components/ErrorBoundary";
import { HomeLayout } from "./components/HomeLayout";
import { PublicPageLayout } from "./components/PublicPageLayout";
import { GameDetailLayout } from "./components/GameDetailLayout";
import { GamePhaseRedirect } from "./components/GamePhaseRedirect";
import { GameReplaceRedirect } from "./components/GameReplaceRedirect";
import { useIsMobile } from "./hooks/use-mobile";
import { useRequiredParams } from "./hooks";
import {
  getVariantsListQueryOptions,
  useGameRetrieveSuspense,
} from "./api/generated/endpoints";
import { isUnstartedGameStatus } from "./util";
import * as Sentry from "@sentry/react";
import { setActiveRouter } from "./observability";
import {
  markNavigationCommitted,
  startFallbackSpan,
  trackNavigations,
} from "./utils/navigationTelemetry";
import { deepLinkStorage, useDeepLink } from "./deepLink";
import { prefetchScreens } from "./utils/lazyScreen";
import {
  isNetworkError,
  isNotFoundError,
  isUnauthorizedError,
} from "./utils/network";

const RouteFallback: React.FC = () => {
  React.useEffect(() => startFallbackSpan(), []);
  return (
    <div className="flex-1 flex items-center justify-center">
      <div className="animate-pulse text-muted-foreground"></div>
    </div>
  );
};

const NavigationTracker: React.FC = () => {
  const location = useLocation();
  React.useEffect(() => {
    markNavigationCommitted();
  }, [location.key]);
  return null;
};

const RootErrorBoundary: React.FC = () => {
  const error = useRouteError() as Error;

  React.useEffect(() => {
    if (
      error &&
      !isNetworkError(error) &&
      !isNotFoundError(error) &&
      !isUnauthorizedError(error)
    ) {
      Sentry.captureException(error);
    }
  }, [error]);

  return <ErrorFallbackUI error={error} />;
};

const HomeLayoutWrapper: React.FC = () => {
  React.useEffect(() => {
    prefetchScreens(Home);
  }, []);

  return (
    <HomeLayout>
      <Outlet />
    </HomeLayout>
  );
};

const GameDetailLayoutWrapper: React.FC = () => {
  return (
    <GameDetailLayout>
      <Outlet />
    </GameDetailLayout>
  );
};

const BlogLayoutWrapper: React.FC = () => {
  return (
    <PublicPageLayout title="Diplicity Blog" titleTo="/blog">
      <Outlet />
    </PublicPageLayout>
  );
};

const CodeOfConductLayoutWrapper: React.FC = () => {
  return (
    <PublicPageLayout title="Code of Conduct" titleTo="/code-of-conduct">
      <Outlet />
    </PublicPageLayout>
  );
};

const DeleteAccountInfoLayoutWrapper: React.FC = () => {
  return (
    <PublicPageLayout title="Delete Account" titleTo="/delete-account">
      <Outlet />
    </PublicPageLayout>
  );
};

const AuthenticatedRoot: React.FC = () => {
  const queryClient = useQueryClient();
  React.useEffect(() => {
    queryClient.prefetchQuery(
      getVariantsListQueryOptions({ query: { meta: { prefetch: true } } })
    );
  }, [queryClient]);
  useDeepLink();
  return (
    <>
      <NavigationTracker />
      <Outlet />
    </>
  );
};

const EMAIL_LINK_PATHS = ["/verify-email", "/reset-password"];

const isEmailLinkPath = (path: string) =>
  EMAIL_LINK_PATHS.includes(new URL(path, "https://diplicity.com").pathname);

const UnauthenticatedRoot: React.FC = () => {
  useDeepLink(isEmailLinkPath);
  return (
    <>
      <NavigationTracker />
      <Outlet />
    </>
  );
};

const DesktopGameIndex: React.FC = () => {
  const { gameId } = useRequiredParams<{ gameId: string }>();
  const { data: game } = useGameRetrieveSuspense(gameId);
  return isUnstartedGameStatus(game.status) ? (
    <GameDetail.GameInfoScreen />
  ) : (
    <GameDetail.OrdersScreen />
  );
};

export const GameIndexRoute: React.FC = () => {
  const isMobile = useIsMobile();
  return (
    <Suspense fallback={<RouteFallback />}>
      {isMobile ? <GameDetail.MapScreen /> : <DesktopGameIndex />}
    </Suspense>
  );
};

const publicRoutes: RouteObject[] = [
  {
    path: "/blog",
    element: <BlogLayoutWrapper />,
    errorElement: <RootErrorBoundary />,
    children: [
      { index: true, element: <Blog.BlogList /> },
      { path: ":slug", element: <Blog.BlogPost /> },
    ],
  },
  {
    path: "/code-of-conduct",
    element: <CodeOfConductLayoutWrapper />,
    errorElement: <RootErrorBoundary />,
    children: [{ index: true, element: <CodeOfConduct /> }],
  },
];

interface RouterProps {
  loggedIn: boolean;
}

export const createAuthenticatedRoutes = (): RouteObject[] => [
  {
    id: "root",
    path: "/",
    element: <AuthenticatedRoot />,
    errorElement: <RootErrorBoundary />,
    children: [
      {
        element: <HomeLayoutWrapper />,
        children: [
          {
            index: true,
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.MyGames />
              </Suspense>
            ),
          },
          {
            path: "find-games",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.FindGames />
              </Suspense>
            ),
          },
          {
            path: "create-game",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.CreateGame />
              </Suspense>
            ),
          },
          {
            path: "account",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.Account />
              </Suspense>
            ),
          },
          {
            path: "delete-account",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.DeleteAccount />
              </Suspense>
            ),
          },
          {
            path: "community",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.Community />
              </Suspense>
            ),
          },
          {
            path: "how-ratings-work",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.HowRatingsWork />
              </Suspense>
            ),
          },
          {
            path: "leaderboard",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.Leaderboard />
              </Suspense>
            ),
          },
          {
            path: "learn-to-play",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.LearnToPlay />
              </Suspense>
            ),
          },
          {
            path: "game-info/:gameId",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.GameInfoScreen />
              </Suspense>
            ),
          },
          {
            path: "player-info/:gameId",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.PlayerInfoScreen />
              </Suspense>
            ),
          },
          {
            path: "nation-preference/:gameId",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.NationPreferenceScreen />
              </Suspense>
            ),
          },
          {
            path: "nation-assignment/:gameId",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.NationAssignmentScreen />
              </Suspense>
            ),
          },
          {
            path: "player/:userId",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Home.PlayerProfileScreen />
              </Suspense>
            ),
          },
          {
            path: "moderation",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Moderation.ModerationQueue />
              </Suspense>
            ),
          },
          {
            path: "moderation/reports/:reportId",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Moderation.ModerationReport />
              </Suspense>
            ),
          },
          {
            path: "variants",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Variants.VariantsList />
              </Suspense>
            ),
          },
          {
            path: "variants/create",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Variants.VariantCreate />
              </Suspense>
            ),
          },
          {
            path: "variants/:variantId/edit",
            element: (
              <Suspense fallback={<RouteFallback />}>
                <Variants.VariantEditRoute />
              </Suspense>
            ),
          },
        ],
      },
      {
        path: "learn-to-play/tutorial",
        element: (
          <Suspense fallback={<RouteFallback />}>
            <Tutorial.TutorialScreen />
          </Suspense>
        ),
      },
      {
        path: "game/:gameId",
        children: [
          // Redirect /game/:gameId to /game/:gameId/phase/:currentPhaseId/orders
          { index: true, element: <GamePhaseRedirect /> },
          {
            path: "replace/:memberId",
            element: <GameReplaceRedirect />,
          },
          {
            path: "phase/:phaseId",
            element: <GameDetailLayoutWrapper />,
            children: [
              { index: true, element: <GameIndexRoute /> },
              {
                path: "orders",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.OrdersScreen />
                  </Suspense>
                ),
              },
              {
                path: "chat",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.ChannelListScreen />
                  </Suspense>
                ),
              },
              {
                path: "chat/channel/create",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.ChannelCreateScreen />
                  </Suspense>
                ),
              },
              {
                path: "chat/channel/:channelId",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.ChannelScreen />
                  </Suspense>
                ),
              },
              {
                path: "chat/channel/:channelId/rename",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.ChannelRenameScreen />
                  </Suspense>
                ),
              },
              {
                path: "chat/channel/:channelId/options",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.ChannelOptionsScreen />
                  </Suspense>
                ),
              },
              {
                path: "game-info",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.GameInfoScreen />
                  </Suspense>
                ),
              },
              {
                path: "game-info/variant",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.VariantDetailsScreen />
                  </Suspense>
                ),
              },
              {
                path: "player-info",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.PlayerInfoScreen />
                  </Suspense>
                ),
              },
              {
                path: "propose-draw",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.ProposeDrawScreen />
                  </Suspense>
                ),
              },
              {
                path: "draw-proposals",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.DrawProposalsScreen />
                  </Suspense>
                ),
              },
              {
                path: "player/:userId",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.PlayerProfileScreen />
                  </Suspense>
                ),
              },
              {
                path: "nation-preference",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.NationPreferenceScreen />
                  </Suspense>
                ),
              },
              {
                path: "member/:memberId",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.MemberScreen />
                  </Suspense>
                ),
              },
              {
                path: "member/:memberId/report",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.ReportMemberScreen />
                  </Suspense>
                ),
              },
              {
                path: "replace/:memberId",
                element: (
                  <Suspense fallback={<RouteFallback />}>
                    <GameDetail.ReplaceScreen />
                  </Suspense>
                ),
              },
            ],
          },
        ],
      },
    ],
  },
  ...publicRoutes,
  {
    path: "*",
    loader: () => redirect("/"),
  },
];

export const createUnauthenticatedRoutes = (): RouteObject[] => [
  {
    element: <UnauthenticatedRoot />,
    children: [
      {
        path: "/",
        element: <Login />,
      },
      {
        path: "/register",
        element: <Register />,
      },
      {
        path: "/forgot-password",
        element: <ForgotPassword />,
      },
      {
        path: "/check-email",
        element: <CheckEmail />,
      },
      {
        path: "/verify-email",
        element: <VerifyEmail />,
      },
      {
        path: "/reset-password",
        element: <ResetPassword />,
      },
    ],
  },
  ...publicRoutes,
  {
    path: "/delete-account",
    element: <DeleteAccountInfoLayoutWrapper />,
    errorElement: <RootErrorBoundary />,
    children: [{ index: true, element: <DeleteAccountInfo /> }],
  },
  {
    path: "*",
    loader: ({ request }) => {
      const url = new URL(request.url);
      const path = `${url.pathname}${url.search}${url.hash}`;
      if (url.pathname !== "/") {
        deepLinkStorage.setPendingPath(path);
      }
      return redirect("/");
    },
  },
];

const Router: React.FC<RouterProps> = ({ loggedIn }) => {
  const router = React.useMemo(() => {
    const created = loggedIn
      ? createBrowserRouter(createAuthenticatedRoutes())
      : createBrowserRouter(createUnauthenticatedRoutes());
    setActiveRouter(created);
    trackNavigations(created);
    return created;
  }, [loggedIn]);

  return <RouterProvider router={router} />;
};

export default Router;
