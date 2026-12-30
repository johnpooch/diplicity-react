import React, { Suspense } from "react";
import { Link } from "react-router";
import { useSuspenseInfiniteQuery } from "@tanstack/react-query";
import { ChevronRight, Loader2 } from "lucide-react";

import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { RowActionButton } from "@/components/ui/role-buttons";
import { BotBadge } from "@/components/BotBadge";
import { MemberAvatar } from "@/components/MemberAvatar";
import { PlayerCommitment } from "@/components/PlayerCommitment";
import { Section, StatRow } from "@/components/Section";
import {
  getUsersGamesListQueryKey,
  usersGamesList,
  useUsersRetrieveSuspense,
  type ParticipationStatusEnum,
  type ReasonEnum,
} from "@/api/generated/endpoints";
import { useInfiniteScroll } from "@/hooks/useInfiniteScroll";

interface PlayerProfileContentProps {
  userId: number;
}

interface ProfileCardProps {
  avatar: React.ReactNode;
  name: React.ReactNode;
  joined: React.ReactNode;
}

const ProfileCard: React.FC<ProfileCardProps> = ({ avatar, name, joined }) => (
  <Card className="overflow-hidden py-0">
    <CardContent className="flex items-center gap-3 p-3">
      {avatar}
      <div className="min-w-0 flex-1">
        {name}
        {joined}
      </div>
    </CardContent>
  </Card>
);

export const PlayerCommitmentSectionSkeleton: React.FC = () => (
  <Section title="Commitment">
    <Skeleton className="m-6 h-64" />
  </Section>
);

export const PlayerCommitmentSection: React.FC<PlayerProfileContentProps> = ({
  userId,
}) => {
  const { data: profile } = useUsersRetrieveSuspense(userId);

  return (
    <Section title="Commitment">
      <PlayerCommitment
        total={profile.commitmentTotal}
        squares={profile.commitmentSquares}
      />
    </Section>
  );
};

const PlayerRatingSectionSkeleton: React.FC = () => (
  <Section title="Rating">
    <Skeleton className="mx-6 my-3 h-5" />
  </Section>
);

const PlayerRatingSection: React.FC<PlayerProfileContentProps> = ({
  userId,
}) => {
  const { data: profile } = useUsersRetrieveSuspense(userId);
  const { rating } = profile;

  return (
    <Section title="Rating">
      {rating === null ? (
        <p className="px-6 py-3 text-sm">No ranked games yet</p>
      ) : (
        <div className="divide-y">
          <StatRow
            label="Rating"
            value={rating.rating.toLocaleString("en-US")}
          />
          {rating.rank === null ? (
            <StatRow label="Leaderboard" value="Not ranked yet" />
          ) : (
            <RowActionButton asChild>
              <Link to="/leaderboard">
                <span className="flex-1">Leaderboard</span>
                <span className="tabular-nums text-muted-foreground">
                  #{rating.rank}
                </span>
                <ChevronRight className="text-muted-foreground" />
              </Link>
            </RowActionButton>
          )}
          <StatRow label="Won" value={rating.won} />
          <StatRow label="Drew" value={rating.drew} />
          <StatRow label="Lost" value={rating.lost} />
          <RowActionButton asChild>
            <Link to="/how-ratings-work">
              <span className="flex-1">How ratings work</span>
              <ChevronRight className="text-muted-foreground" />
            </Link>
          </RowActionButton>
        </div>
      )}
    </Section>
  );
};

const resultLabel: Record<ParticipationStatusEnum, string> = {
  game_master: "Game master",
  replaced: "Replaced",
  removed: "Removed",
  withdrawn: "Withdrawn",
  won: "Won",
  drew: "Drew",
  eliminated: "Eliminated",
  civil_disorder: "Civil disorder",
  seat_unconfirmed: "Seat not confirmed",
  seat_confirmed: "Seat confirmed",
  joined: "Joined",
  playing: "Survived",
};

const formatChange = (change: number) =>
  change > 0 ? `+${change}` : change < 0 ? `−${Math.abs(change)}` : "0";

const PlayerCompletedGamesSectionSkeleton: React.FC = () => (
  <Section title="Completed games">
    <Skeleton className="mx-6 my-3 h-10" />
  </Section>
);

const PlayerCompletedGamesSection: React.FC<PlayerProfileContentProps> = ({
  userId,
}) => {
  const { data, fetchNextPage, hasNextPage, isFetchingNextPage } =
    useSuspenseInfiniteQuery({
      queryKey: [...getUsersGamesListQueryKey(userId), "infinite"],
      queryFn: ({ pageParam }) => usersGamesList(userId, { page: pageParam }),
      initialPageParam: 1,
      getNextPageParam: lastPage => {
        if (!lastPage.next) return undefined;
        const page = new URL(lastPage.next).searchParams.get("page");
        return page ? Number(page) : undefined;
      },
    });
  const sentinelRef = useInfiniteScroll(
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage
  );

  const games = data.pages.flatMap(page => page.results);

  return (
    <Section title="Completed games">
      {games.length === 0 ? (
        <p className="px-6 py-3 text-sm">No completed games yet</p>
      ) : (
        <>
          <div className="divide-y">
            {games.map(game => (
              <RowActionButton key={game.gameId} asChild>
                <Link to={`/game/${game.gameId}`}>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">{game.gameName}</span>
                    <span className="block truncate text-muted-foreground">
                      {[
                        game.variantName,
                        game.nation,
                        resultLabel[game.participationStatus],
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </span>
                  {game.ratingChange !== null && (
                    <span className="tabular-nums text-muted-foreground">
                      {formatChange(game.ratingChange)}
                    </span>
                  )}
                  <ChevronRight className="text-muted-foreground" />
                </Link>
              </RowActionButton>
            ))}
          </div>
          {isFetchingNextPage && (
            <div className="flex justify-center py-3">
              <Loader2 className="animate-spin" />
            </div>
          )}
          <div ref={sentinelRef} />
        </>
      )}
    </Section>
  );
};

const markLabel: Record<ReasonEnum, string> = {
  abuse_and_harassment: "Abuse and harassment",
  multiple_accounts: "Multiple accounts",
  secret_teaming: "Secret teaming",
  abuse_of_admin_powers: "Abuse of admin powers",
  other: "Other conduct violation",
};

export const PlayerConductSectionSkeleton: React.FC = () => (
  <Section title="Conduct history">
    <Skeleton className="mx-6 my-3 h-5" />
  </Section>
);

export const PlayerConductSection: React.FC<PlayerProfileContentProps> = ({
  userId,
}) => {
  const { data: profile } = useUsersRetrieveSuspense(userId);

  return (
    <Section title="Conduct history">
      {profile.marks.length === 0 ? (
        <p className="px-6 py-3 text-sm">No bad conduct</p>
      ) : (
        <div className="divide-y">
          {profile.marks.map(mark => (
            <StatRow
              key={`${mark.reason}-${mark.createdAt}`}
              label={markLabel[mark.reason]}
              value={new Date(mark.createdAt).toLocaleDateString(undefined, {
                day: "numeric",
                month: "short",
                year: "numeric",
              })}
            />
          ))}
        </div>
      )}
    </Section>
  );
};

export const PlayerProfileContentSkeleton: React.FC = () => (
  <div className="space-y-4">
    <ProfileCard
      avatar={<Skeleton className="size-12 rounded-full" />}
      name={<Skeleton className="my-0.5 h-5 w-32" />}
      joined={<Skeleton className="my-0.5 h-4 w-40" />}
    />
    <Section title="Games">
      <div className="divide-y">
        <StatRow label="Active" value={<Skeleton className="h-5 w-6" />} />
        <StatRow label="Finished" value={<Skeleton className="h-5 w-6" />} />
      </div>
    </Section>
    <PlayerCommitmentSectionSkeleton />
    <PlayerRatingSectionSkeleton />
    <PlayerConductSectionSkeleton />
    <PlayerCompletedGamesSectionSkeleton />
  </div>
);

export const PlayerProfileContent: React.FC<PlayerProfileContentProps> = ({
  userId,
}) => {
  const { data: profile } = useUsersRetrieveSuspense(userId);
  const isBot = profile.botKind !== null;

  return (
    <div className="space-y-4">
      <ProfileCard
        avatar={
          <MemberAvatar
            name={profile.name}
            picture={profile.picture}
            isBot={isBot}
            className="size-12"
          />
        }
        name={
          <div className="flex items-center gap-2">
            <h2 className="font-medium truncate">{profile.name}</h2>
            {profile.publicCode && (
              <span className="shrink-0 text-sm text-muted-foreground">
                #{profile.publicCode}
              </span>
            )}
            {isBot && <BotBadge botKind={profile.botKind} />}
          </div>
        }
        joined={
          profile.createdAt && (
            <p className="text-sm text-muted-foreground truncate">
              Joined{" "}
              {new Date(profile.createdAt).toLocaleDateString(undefined, {
                year: "numeric",
                month: "long",
              })}
            </p>
          )
        }
      />

      <Section title="Games">
        <div className="divide-y">
          <StatRow label="Active" value={profile.activeGames} />
          <StatRow label="Finished" value={profile.totalGames} />
        </div>
      </Section>

      {!isBot && (
        <>
          <PlayerCommitmentSection userId={userId} />
          <PlayerRatingSection userId={userId} />
          <PlayerConductSection userId={userId} />
        </>
      )}

      <Suspense fallback={<PlayerCompletedGamesSectionSkeleton />}>
        <PlayerCompletedGamesSection userId={userId} />
      </Suspense>
    </div>
  );
};
