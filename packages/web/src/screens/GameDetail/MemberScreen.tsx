import React, { Suspense } from "react";
import { Link, useNavigate } from "react-router";
import { ChevronRight, Flag, Star, Swords } from "lucide-react";
import { GameDetailAppBar } from "./AppBar";
import { ActionList } from "@/components/ActionList";
import { BotBadge } from "@/components/BotBadge";
import { MemberAvatar } from "@/components/MemberAvatar";
import { NationFlag, findNationFlagUrl } from "@/components/NationFlag";
import { Panel } from "@/components/Panel";
import {
  PlayerCommitmentSection,
  PlayerCommitmentSectionSkeleton,
  PlayerConductSection,
  PlayerConductSectionSkeleton,
} from "@/components/PlayerProfileContent";
import { PlayerCode } from "@/components/PlayerCode";
import { QueryErrorBoundary } from "@/components/QueryErrorBoundary";
import { SettingsTable, type SettingsRow } from "@/components/SettingsTable";
import { SecondaryButton } from "@/components/ui/role-buttons";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  useGameMemberRatingRetrieveSuspense,
  useGameMemberRetrieveSuspense,
  useGameRetrieveSuspense,
  MemberDetail,
  ParticipationStatusEnum,
  RatingPairingOutput,
} from "@/api/generated/endpoints";
import { useGameVariant } from "@/hooks/useGameVariant";
import { useRequiredParams } from "@/hooks";

const PARTICIPATION_LABELS: Record<ParticipationStatusEnum, string> = {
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
  playing: "Playing",
};

const formatRating = (rating: number) =>
  Math.round(rating).toLocaleString("en-US");

const formatChange = (change: number) => {
  const rounded = Math.round(change);
  if (rounded > 0) return `+${rounded}`;
  if (rounded < 0) return `−${Math.abs(rounded)}`;
  return "0";
};

const pairingResult = (pairing: RatingPairingOutput) => {
  const opponent = pairing.opponent.nation ?? pairing.opponent.name;
  if (pairing.score === 1) return `Beat ${opponent}`;
  if (pairing.score === 0) return `Lost to ${opponent}`;
  return `Tied with ${opponent}`;
};

interface RatingSectionProps {
  memberId: number;
}

const RatingSection: React.FC<RatingSectionProps> = ({ memberId }) => {
  const { gameId } = useRequiredParams<{ gameId: string }>();
  const { data: rating } = useGameMemberRatingRetrieveSuspense(
    gameId,
    memberId
  );

  const rows: SettingsRow[] = [
    {
      key: "before",
      label: "Before",
      value: formatRating(rating.ratingBefore),
    },
    { key: "after", label: "After", value: formatRating(rating.ratingAfter) },
    {
      key: "change",
      label: "Change",
      value: formatChange(rating.ratingChange),
      text: rating.protected
        ? "A replacement's rating can only go up. This result would have lowered it, so it was not applied."
        : undefined,
    },
  ];

  return (
    <>
      <section className="flex flex-col gap-2">
        <h2 className="text-sm font-medium text-muted-foreground">Rating</h2>
        <SettingsTable rows={rows} />
      </section>
      {rating.pairings.length > 0 && (
        <section className="flex flex-col gap-2">
          <h2 className="text-sm font-medium text-muted-foreground">
            Rating breakdown
          </h2>
          <Card className="overflow-hidden py-0">
            <CardContent className="flex flex-col divide-y p-0">
              {rating.pairings.map(pairing => (
                <div
                  key={pairing.id}
                  className="flex items-center justify-between gap-4 px-6 py-3 text-sm"
                >
                  <div className="min-w-0">
                    <p className="truncate">{pairingResult(pairing)}</p>
                    <p className="truncate text-muted-foreground">
                      {[
                        pairing.opponent.nation ? pairing.opponent.name : null,
                        formatRating(pairing.opponentRating),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </p>
                  </div>
                  <span className="tabular-nums text-muted-foreground">
                    {formatChange(pairing.change)}
                  </span>
                </div>
              ))}
            </CardContent>
          </Card>
        </section>
      )}
    </>
  );
};

const RatingSectionSkeleton: React.FC = () => (
  <div className="flex flex-col gap-2">
    <Skeleton className="h-4 w-16" />
    <Skeleton className="h-[136px] w-full rounded-xl" />
  </div>
);

const roleLabel = (member: MemberDetail) => {
  if (member.participationStatus === "game_master") return "Game master";
  if (member.isAdmin) return "Admin";
  return null;
};

interface PlayerCardProps {
  member: MemberDetail;
  profilePath: string;
}

const PlayerCard: React.FC<PlayerCardProps> = ({ member, profilePath }) => {
  const { gameId } = useRequiredParams<{ gameId: string }>();
  const { data: game } = useGameRetrieveSuspense(gameId);
  const variant = useGameVariant(game);
  const role = roleLabel(member);

  const content = (
    <CardContent className="flex items-center gap-3 p-3">
      <div className="relative">
        <MemberAvatar
          name={member.name}
          picture={member.picture}
          isBot={member.isBot}
          className="size-12"
        />
        {member.nation && variant && (
          <NationFlag
            flagUrl={findNationFlagUrl(variant.nations, member.nation)}
            alt={member.nation}
            className="absolute -bottom-0.5 -right-0.5 size-5 rounded-full ring-2 ring-background"
          />
        )}
      </div>
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2">
          <p className="font-medium truncate">{member.nation ?? member.name}</p>
          {!member.nation && <PlayerCode code={member.publicCode} />}
        </div>
        {(member.nation || role) && (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            {member.nation && (
              <>
                <span className="truncate">{member.name}</span>
                <PlayerCode code={member.publicCode} />
              </>
            )}
            {role && (
              <span className="shrink-0">
                {member.nation ? `· ${role}` : role}
              </span>
            )}
          </div>
        )}
        {member.isBot && <BotBadge botKind={member.botKind} className="mt-1" />}
      </div>
      {member.supplyCenterCount !== null && member.unitCount !== null && (
        <div className="flex items-center gap-2.5 text-sm text-muted-foreground">
          <span
            className="inline-flex items-center gap-1"
            aria-label={`Supply centres: ${member.supplyCenterCount}`}
          >
            <Star className="size-3" />
            {member.supplyCenterCount}
          </span>
          <span
            className="inline-flex items-center gap-1"
            aria-label={`Units: ${member.unitCount}`}
          >
            <Swords className="size-3" />
            {member.unitCount}
          </span>
        </div>
      )}
      {member.userId !== null && (
        <ChevronRight className="size-4 text-muted-foreground" />
      )}
    </CardContent>
  );

  return (
    <Card className="overflow-hidden py-0">
      {member.userId !== null ? (
        <Link
          to={profilePath}
          aria-label={`View profile for ${member.name}`}
          className="hover:bg-accent/50"
        >
          {content}
        </Link>
      ) : (
        content
      )}
    </Card>
  );
};

const MemberContent: React.FC = () => {
  const navigate = useNavigate();
  const { gameId, phaseId, memberId } = useRequiredParams<{
    gameId: string;
    phaseId: string;
    memberId: string;
  }>();
  const { data: game } = useGameRetrieveSuspense(gameId);
  const { data: member } = useGameMemberRetrieveSuspense(
    gameId,
    Number(memberId)
  );
  const isGameMaster = member.participationStatus === "game_master";
  const showsHistory = !game.anonymous && !member.isBot;

  const gameRows: SettingsRow[] = [
    ...(isGameMaster
      ? []
      : [
          {
            key: "nation",
            label: "Nation",
            value: member.nation ?? "Unassigned",
          },
        ]),
    {
      key: "status",
      label: "Participation status",
      value: PARTICIPATION_LABELS[member.participationStatus],
    },
    ...(isGameMaster || member.nmrExtensionsAllowed === 0
      ? []
      : [
          {
            key: "extensions",
            label: "Deadline extensions",
            value: `${member.nmrExtensionsRemaining} of ${member.nmrExtensionsAllowed} remaining`,
          },
        ]),
  ];

  return (
    <ActionList
      gameId={gameId}
      actions={member.actions}
      member={member}
      onMemberGone={() =>
        navigate(`/game/${gameId}/phase/${phaseId}/player-info`)
      }
    >
      {({ primaryActions, rowActions }) => (
        <>
          <Panel.Content className="px-3 py-4 md:p-2">
            <div className="flex flex-col gap-4">
              <PlayerCard
                member={member}
                profilePath={`/game/${gameId}/phase/${phaseId}/player/${member.userId}?member=${member.id}`}
              />
              <section className="flex flex-col gap-2">
                <h2 className="text-sm font-medium text-muted-foreground">
                  In this game
                </h2>
                <SettingsTable rows={gameRows} />
              </section>
              {showsHistory && member.userId !== null && (
                <Suspense fallback={<PlayerCommitmentSectionSkeleton />}>
                  <PlayerCommitmentSection userId={member.userId} />
                </Suspense>
              )}
              {member.rated && (
                <Suspense fallback={<RatingSectionSkeleton />}>
                  <RatingSection memberId={member.id} />
                </Suspense>
              )}
              {showsHistory && member.userId !== null && (
                <Suspense fallback={<PlayerConductSectionSkeleton />}>
                  <PlayerConductSection userId={member.userId} />
                </Suspense>
              )}
              {member.nationPreferences !== null && (
                <section className="flex flex-col gap-2">
                  <h2 className="text-sm font-medium text-muted-foreground">
                    Your settings
                  </h2>
                  <Card className="overflow-hidden py-0">
                    <Link
                      to={`/game/${gameId}/phase/${phaseId}/nation-preference`}
                      className="flex items-center justify-between gap-4 px-6 py-3 text-sm hover:bg-accent/50"
                    >
                      <span>Nation preferences</span>
                      <span className="flex min-w-0 items-center gap-1 text-muted-foreground">
                        <span className="truncate">
                          {member.nationPreferences.length > 0
                            ? member.nationPreferences.join(", ")
                            : "Not set"}
                        </span>
                        <ChevronRight className="size-4 shrink-0" />
                      </span>
                    </Link>
                  </Card>
                </section>
              )}
              {rowActions}
              {member.canReport && (
                <SecondaryButton asChild>
                  <Link
                    to={`/game/${gameId}/phase/${phaseId}/member/${member.id}/report`}
                  >
                    <Flag />
                    Report player
                  </Link>
                </SecondaryButton>
              )}
              {member.alreadyReported && (
                <SecondaryButton disabled>
                  <Flag />
                  Report player
                </SecondaryButton>
              )}
            </div>
          </Panel.Content>
          {primaryActions && <Panel.Footer>{primaryActions}</Panel.Footer>}
        </>
      )}
    </ActionList>
  );
};

const MemberContentSkeleton: React.FC = () => (
  <Panel.Content className="px-3 py-4 md:p-2">
    <div className="flex flex-col gap-4">
      <Skeleton className="h-[74px] w-full rounded-xl" />
      <div className="flex flex-col gap-2">
        <Skeleton className="h-4 w-24" />
        <Skeleton className="h-[136px] w-full rounded-xl" />
      </div>
      <Skeleton className="h-9 w-full" />
    </div>
  </Panel.Content>
);

const MemberScreen: React.FC = () => {
  const navigate = useNavigate();
  const { gameId, phaseId } = useRequiredParams<{
    gameId: string;
    phaseId: string;
  }>();

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <GameDetailAppBar
        title="Player Details"
        onNavigateBack={() =>
          navigate(`/game/${gameId}/phase/${phaseId}/player-info`)
        }
        variant="secondary"
      />
      <div className="flex-1 overflow-y-auto">
        <Panel>
          <QueryErrorBoundary>
            <Suspense fallback={<MemberContentSkeleton />}>
              <MemberContent />
            </Suspense>
          </QueryErrorBoundary>
        </Panel>
      </div>
    </div>
  );
};

export { MemberScreen };
