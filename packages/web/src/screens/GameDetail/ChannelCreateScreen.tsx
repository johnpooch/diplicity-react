import React, { Suspense } from "react";
import { useNavigate } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { AxiosError } from "axios";
import { toast } from "sonner";
import { useRequiredParams } from "@/hooks";

import { QueryErrorBoundary } from "@/components/QueryErrorBoundary";
import { PrimaryButton } from "@/components/ui/role-buttons";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";
import { BotBadge } from "@/components/BotBadge";
import { MemberAvatar } from "@/components/MemberAvatar";
import { Card, CardContent } from "@/components/ui/card";
import {
  NationFlag,
  findNationFlagUrl,
  findNationColor,
} from "@/components/NationFlag";
import { cn } from "@/lib/utils";
import { useGameVariant } from "@/hooks/useGameVariant";
import { GameDetailAppBar } from "./AppBar";
import { Panel } from "../../components/Panel";
import {
  getGamesChannelPreviewsListQueryKey,
  useGameRetrieveSuspense,
  useGamesChannelsCreateCreate,
  type Member,
} from "@/api/generated/endpoints";

const CHANNEL_TITLE_MAX_LENGTH = 50;

const channelSchema = z.object({
  title: z
    .string()
    .max(
      CHANNEL_TITLE_MAX_LENGTH,
      `Channel names cannot be longer than ${CHANNEL_TITLE_MAX_LENGTH} characters.`
    ),
  memberIds: z.array(z.number()),
});

type ChannelFormValues = z.infer<typeof channelSchema>;

const createChannelErrorMessage = (error: unknown, fallback: string) => {
  const data = (error as AxiosError<{ memberIds?: string[]; detail?: string }>)
    .response?.data;
  return data?.memberIds?.[0] ?? data?.detail ?? fallback;
};

const MemberRow: React.FC<{
  member: Member;
  nationFlagUrl: string | null;
  nationColor: string | null;
  selected: boolean;
  disabled: boolean;
  onToggle: () => void;
}> = ({ member, nationFlagUrl, nationColor, selected, disabled, onToggle }) => {
  const nation = member.nation ?? member.name;

  return (
    <label
      className={cn(
        "flex w-full cursor-pointer items-center gap-3 p-3 transition-colors hover:bg-accent/50",
        selected && "bg-accent/50"
      )}
    >
      <div className="relative size-12 shrink-0">
        <NationFlag
          flagUrl={nationFlagUrl}
          alt={nation}
          size="lg"
          className="size-12"
          color={nationColor}
        />
        <span className="absolute -bottom-0.5 -right-0.5">
          <MemberAvatar
            name={member.name}
            picture={member.picture}
            isBot={member.isBot}
            className="size-5 ring-2 ring-card"
            fallbackClassName="text-[8px]"
          />
        </span>
      </div>
      <div className="min-w-0 flex-1">
        <p className="truncate font-semibold leading-tight">{nation}</p>
        <div className="flex items-center gap-2">
          <p className="truncate text-sm text-muted-foreground">
            {member.name}
          </p>
          {member.isBot && <BotBadge botKind={member.botKind} />}
        </div>
      </div>
      <Checkbox
        checked={selected}
        onCheckedChange={onToggle}
        disabled={disabled}
        aria-label={`Select ${nation}`}
      />
    </label>
  );
};

const ChannelCreateScreen: React.FC = () => {
  const { gameId, phaseId } = useRequiredParams<{
    gameId: string;
    phaseId: string;
  }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const { data: game } = useGameRetrieveSuspense(gameId);
  const variant = useGameVariant(game);
  const variantNations = variant?.nations ?? [];
  const createChannelMutation = useGamesChannelsCreateCreate();

  const form = useForm<ChannelFormValues>({
    resolver: zodResolver(channelSchema),
    defaultValues: { title: "", memberIds: [] },
  });

  const handleCreateChannel = async (values: ChannelFormValues) => {
    try {
      const response = await createChannelMutation.mutateAsync({
        gameId: gameId,
        data: {
          memberIds: values.memberIds,
          title: values.title,
        },
      });
      queryClient.invalidateQueries({
        queryKey: getGamesChannelPreviewsListQueryKey(gameId),
      });
      toast.success("Channel created successfully");
      if (response) {
        navigate(
          `/game/${gameId}/phase/${phaseId}/chat/channel/${response.id}`
        );
      }
    } catch (error) {
      toast.error(createChannelErrorMessage(error, "Failed to create channel"));
    }
  };

  const handleBack = () => {
    navigate(`/game/${gameId}/phase/${phaseId}/chat`);
  };

  const isSubmitting = createChannelMutation.isPending;

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <GameDetailAppBar
        title="Create channel"
        variant="secondary"
        onNavigateBack={handleBack}
      />
      <div className="flex-1 overflow-y-auto">
        <Panel>
          <Form {...form}>
            <form
              onSubmit={form.handleSubmit(handleCreateChannel)}
              className="flex min-h-0 flex-1 flex-col"
            >
              <Panel.Content className="flex flex-col gap-4 px-3 py-4 md:p-2">
                <FormField
                  control={form.control}
                  name="title"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>Channel name</FormLabel>
                      <FormControl>
                        <Input
                          placeholder="Optional"
                          maxLength={CHANNEL_TITLE_MAX_LENGTH}
                          disabled={isSubmitting}
                          {...field}
                        />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
                <FormField
                  control={form.control}
                  name="memberIds"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel className="text-muted-foreground">
                        Members
                      </FormLabel>
                      <FormControl>
                        <Card className="overflow-hidden py-0">
                          <CardContent className="flex flex-col divide-y p-0">
                            {game.members
                              .filter(m => !m.isCurrentUser && !m.kicked)
                              .map(member => (
                                <MemberRow
                                  key={member.id}
                                  member={member}
                                  nationFlagUrl={findNationFlagUrl(
                                    variantNations,
                                    member.nation
                                  )}
                                  nationColor={findNationColor(
                                    variantNations,
                                    member.nation
                                  )}
                                  selected={field.value.includes(member.id)}
                                  disabled={isSubmitting}
                                  onToggle={() =>
                                    field.onChange(
                                      field.value.includes(member.id)
                                        ? field.value.filter(
                                            id => id !== member.id
                                          )
                                        : [...field.value, member.id]
                                    )
                                  }
                                />
                              ))}
                          </CardContent>
                        </Card>
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
              </Panel.Content>
              <Panel.Footer>
                <PrimaryButton
                  type="submit"
                  className="w-full"
                  disabled={isSubmitting}
                >
                  Create channel
                </PrimaryButton>
              </Panel.Footer>
            </form>
          </Form>
        </Panel>
      </div>
    </div>
  );
};

const ChannelCreateScreenSuspense: React.FC = () => (
  <QueryErrorBoundary>
    <Suspense fallback={<div></div>}>
      <ChannelCreateScreen />
    </Suspense>
  </QueryErrorBoundary>
);

export { ChannelCreateScreenSuspense as ChannelCreateScreen };
