import React, { Suspense } from "react";
import { Link, useSearchParams } from "react-router";
import { useSuspenseInfiniteQuery } from "@tanstack/react-query";
import { CircleCheck, History, Inbox, Loader2 } from "lucide-react";

import { ScreenHeader } from "@/components/ui/screen-header";
import { ScreenContainer } from "@/components/ui/screen-container";
import { Button } from "@/components/ui/button";
import { PrimaryButton, SecondaryButton } from "@/components/ui/role-buttons";
import { Skeleton } from "@/components/ui/skeleton";
import { MyGameCard } from "@/components/MyGameCard";
import { ViewSelector } from "@/components/ViewSelector";
import { Notice } from "@/components/Notice";
import { QueryErrorBoundary } from "@/components/QueryErrorBoundary";
import {
  gamesMineFinishedList,
  getGamesMineFinishedListQueryKey,
  useGamesMineCurrentRetrieveSuspense,
  type MyGamesSectionKeyEnum,
} from "@/api/generated/endpoints";
import { useInfiniteScroll } from "@/hooks/useInfiniteScroll";

const views = [
  { key: "current", label: "Current" },
  { key: "finished", label: "Finished" },
] as const;

type View = (typeof views)[number]["key"];

const sectionTitles: Record<MyGamesSectionKeyEnum, string> = {
  needs_attention: "Needs attention",
  managing: "Managing",
  active: "Active",
  mustering: "Mustering",
  pending: "Pending",
  recently_finished: "Recently finished",
  sandbox: "Sandbox",
};

const useView = (): View =>
  useSearchParams()[0].get("view") === "finished" ? "finished" : "current";

const CurrentGames: React.FC = () => {
  const { data } = useGamesMineCurrentRetrieveSuspense({
    query: { staleTime: 0 },
  });

  if (data.sections.length === 0) {
    return (
      <Notice
        title="No current games"
        message="Find a game to join or create a new one."
        icon={Inbox}
        actions={
          <>
            <div className="flex gap-2">
              <PrimaryButton asChild>
                <Link to="/find-games">Find games</Link>
              </PrimaryButton>
              <SecondaryButton asChild>
                <Link to="/create-game">Create a game</Link>
              </SecondaryButton>
            </div>
            <Button asChild variant="link">
              <Link to="?view=finished">Show finished games</Link>
            </Button>
          </>
        }
      />
    );
  }

  const hasAttention = data.sections.some(
    section => section.key === "needs_attention"
  );

  return (
    <div className="space-y-6">
      {!hasAttention && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <CircleCheck className="size-4" />
          You're all caught up
        </p>
      )}
      {data.sections.map(section => (
        <section key={section.key} className="space-y-3">
          <h2 className="flex items-center gap-2 font-semibold">
            {section.key === "needs_attention" && (
              <span className="size-2 rounded-full bg-amber-500" />
            )}
            {sectionTitles[section.key]}
          </h2>
          {section.games.map(game => (
            <MyGameCard key={game.id} game={game} />
          ))}
        </section>
      ))}
    </div>
  );
};

const FinishedGames: React.FC = () => {
  const { data, fetchNextPage, hasNextPage, isFetchingNextPage } =
    useSuspenseInfiniteQuery({
      queryKey: [...getGamesMineFinishedListQueryKey(), "infinite"],
      queryFn: ({ pageParam }) => gamesMineFinishedList({ page: pageParam }),
      initialPageParam: 1,
      getNextPageParam: lastPage => {
        if (!lastPage.next) return undefined;
        const page = new URL(lastPage.next).searchParams.get("page");
        return page ? Number(page) : undefined;
      },
      staleTime: 0,
    });
  const sentinelRef = useInfiniteScroll(
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage
  );
  const games = data.pages.flatMap(page => page.results);

  if (games.length === 0) {
    return (
      <Notice
        title="No finished games yet"
        message="Games you finish, leave or are eliminated from will appear here."
        icon={History}
      />
    );
  }

  return (
    <div className="space-y-3">
      {games.map(game => (
        <MyGameCard key={game.id} game={game} />
      ))}
      {isFetchingNextPage && (
        <div className="flex justify-center py-4">
          <Loader2 className="animate-spin" />
        </div>
      )}
      <div ref={sentinelRef} />
    </div>
  );
};

interface MyGamesSkeletonProps {
  view: View;
}

const MyGamesSkeleton: React.FC<MyGamesSkeletonProps> = ({ view }) => (
  <div className="space-y-3">
    {view === "current" && <Skeleton className="h-6 w-32" />}
    {[0, 1, 2].map(index => (
      <div
        key={index}
        className="flex flex-col overflow-hidden rounded-xl border md:flex-row"
      >
        <Skeleton className="h-40 rounded-none md:h-44 md:w-48" />
        <div className="flex flex-col gap-2 p-4 md:py-3">
          <Skeleton className="h-5 w-40" />
          <Skeleton className="h-4 w-28" />
        </div>
      </div>
    ))}
  </div>
);

const MyGamesSuspense: React.FC = () => {
  const view = useView();
  const [, setSearchParams] = useSearchParams();

  return (
    <ScreenContainer>
      <ScreenHeader
        title="My Games"
        actions={
          <ViewSelector
            options={views}
            value={view}
            defaultValue="current"
            onChange={next =>
              setSearchParams(next === "finished" ? { view: next } : {})
            }
            label="Choose game view"
            title="View games"
            description="Choose which games to show"
          />
        }
      />
      <QueryErrorBoundary key={view}>
        <Suspense fallback={<MyGamesSkeleton view={view} />}>
          {view === "finished" ? <FinishedGames /> : <CurrentGames />}
        </Suspense>
      </QueryErrorBoundary>
    </ScreenContainer>
  );
};

export { MyGamesSuspense as MyGames };
