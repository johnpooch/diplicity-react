import React, { Suspense, useState } from "react";
import { flushSync } from "react-dom";
import { useNavigate, useSearchParams } from "react-router";
import { useForm, Control } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import {
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Calendar,
  Check,
  Clock,
  Map,
  User,
  Users,
} from "lucide-react";
import { toast } from "sonner";

import { Alert, AlertDescription } from "@/components/ui/alert";

import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ScreenCard, ScreenCardContent } from "@/components/ui/screen-card";
import { ScreenHeader } from "@/components/ui/screen-header";
import { ScreenContainer } from "@/components/ui/screen-container";
import { ScreenFooter } from "@/components/ScreenFooter";
import { QueryErrorBoundary } from "@/components/QueryErrorBoundary";
import { PrimaryButton, SecondaryButton } from "@/components/ui/role-buttons";
import { Input } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Form,
  FormControl,
  FormDescription,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";

import { cn } from "@/lib/utils";
import { randomGameName } from "@/util";
import { Notice } from "@/components/Notice";
import { ExpandableMapPreview } from "@/components/ExpandableMapPreview";
import { DeadlineSummary } from "@/components/DeadlineSummary";
import {
  DURATION_OPTIONS,
  DURATION_ENUM_VALUES,
  PRIVATE_ONLY_DURATION_OPTIONS,
  PRIVATE_ONLY_DURATION_VALUES,
  FREQUENCY_OPTIONS,
  TIMEZONE_OPTIONS,
  NMR_EXTENSION_OPTIONS,
} from "@/constants";
import {
  useVariantsListSuspense,
  useVariantsRetrieve,
  useUserRetrieveSuspense,
  useGameCreate,
  useSandboxGameCreate,
  getGamesFindSimilarRetrieveQueryOptions,
  GameBotKindEnum,
  GameList,
  Variant,
} from "@/api/generated/endpoints";
import { useQueryClient } from "@tanstack/react-query";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { useCheckNotificationPermission } from "@/hooks/useCheckNotificationPermission";
import { CREATE_GAME_PARAM } from "@/utils/routes";
import { countPlayableNations } from "@/utils/playableNations";

const gameSchema = z.object({
  name: z
    .string()
    .min(1, "Game name is required")
    .max(100, "Game name must be less than 100 characters"),
  variantId: z.string().min(1, "Please select a variant"),
  mode: z.enum(["standard", "gunboat", "sandbox"] as const),
  private: z.boolean(),
  anonymous: z.boolean(),
  gameMaster: z.boolean(),
  deadlineMode: z.enum(["duration", "fixed_time"] as const),
  movementPhaseDuration: z.enum(DURATION_ENUM_VALUES).optional(),
  retreatPhaseDuration: z.enum(DURATION_ENUM_VALUES).optional().nullable(),
  fixedDeadlineTime: z.string().optional().nullable(),
  fixedDeadlineTimezone: z.string().optional().nullable(),
  movementFrequency: z
    .enum(["hourly", "daily", "every_2_days", "weekly"] as const)
    .optional()
    .nullable(),
  retreatFrequency: z
    .enum(["hourly", "daily", "every_2_days", "weekly"] as const)
    .optional()
    .nullable(),
  nmrExtensionsAllowed: z.enum(["0", "1", "2"] as const),
  committedOnly: z.boolean(),
  ranked: z.boolean(),
  botKind: z.nativeEnum(GameBotKindEnum),
});

type GameFormValues = z.infer<typeof gameSchema>;
type GameMode = GameFormValues["mode"];

const modeToBackendFields = (
  mode: "standard" | "gunboat",
  anonymous: boolean
) =>
  ({
    anonymous: mode === "gunboat" || anonymous,
    pressType: mode === "gunboat" ? "no_press" : "full_press",
  }) as const;

interface MetadataRow {
  label: string;
  value?: string | React.ReactNode;
  text?: string;
  icon?: React.ReactNode;
}

interface GameMetadataTableProps {
  rows: MetadataRow[];
}

const GameMetadataTable: React.FC<GameMetadataTableProps> = ({ rows }) => {
  return (
    <div className="divide-y border rounded-lg">
      {rows.map((row, index) =>
        row.text ? (
          <div key={index} className="p-4">
            <div className="flex items-center gap-3 mb-1">
              {row.icon}
              <span className="text-sm">{row.label}</span>
            </div>
            <p className="text-sm text-muted-foreground whitespace-pre-line pl-7">
              {row.text}
            </p>
          </div>
        ) : (
          <div key={index} className="flex items-center justify-between p-4">
            <div className="flex items-center gap-3">
              {row.icon}
              <span className="text-sm">{row.label}</span>
            </div>
            <span className="text-sm text-muted-foreground">{row.value}</span>
          </div>
        )
      )}
    </div>
  );
};

type VariantCategory = "official" | "community";

interface VariantSelectorProps {
  control: Control<GameFormValues>;
  name: "variantId";
  disabled?: boolean;
  category: VariantCategory;
  onCategoryChange: (category: VariantCategory) => void;
  variants: Variant[];
  selectedVariant?: Variant;
}

const VariantSelector: React.FC<VariantSelectorProps> = ({
  control,
  name,
  disabled,
  category,
  onCategoryChange,
  variants,
  selectedVariant,
}) => {
  return (
    <div className="space-y-4">
      <FormField
        control={control}
        name={name}
        render={({ field }) => (
          <FormItem>
            <FormLabel>Variant</FormLabel>

            <Tabs
              value={category}
              onValueChange={value =>
                onCategoryChange(value as VariantCategory)
              }
              className="w-full"
            >
              <TabsList className="w-full">
                <TabsTrigger
                  value="official"
                  className="flex-1"
                  disabled={disabled}
                >
                  Official
                </TabsTrigger>
                <TabsTrigger
                  value="community"
                  className="flex-1"
                  disabled={disabled}
                >
                  Community
                </TabsTrigger>
              </TabsList>
            </Tabs>

            {variants.length === 0 ? (
              <Notice
                icon={Map}
                title={
                  category === "official"
                    ? "No official variants yet"
                    : "No community variants yet"
                }
                message={
                  category === "official"
                    ? "Official variants will appear here once published."
                    : "Community variants will appear here once published."
                }
              />
            ) : (
              <Select
                onValueChange={field.onChange}
                value={field.value}
                disabled={disabled}
              >
                <FormControl>
                  <SelectTrigger>
                    <SelectValue placeholder="Select a variant" />
                  </SelectTrigger>
                </FormControl>
                <SelectContent>
                  {variants.map(variant => (
                    <SelectItem key={variant.id} value={variant.id}>
                      {variant.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
            <FormMessage />
          </FormItem>
        )}
      />

      {selectedVariant?.templatePhase ? (
        <ExpandableMapPreview
          variant={selectedVariant}
          phase={selectedVariant.templatePhase}
          style={{ width: "100%", height: "100%" }}
        />
      ) : null}

      {selectedVariant ? (
        <GameMetadataTable
          rows={[
            {
              label: "Number of nations",
              value: countPlayableNations(selectedVariant.nations).toString(),
              icon: <Users className="size-4" />,
            },
            {
              label: "Start year",
              value: selectedVariant?.templatePhase.year.toString(),
              icon: <Calendar className="size-4" />,
            },
            {
              label: "Original author",
              value: selectedVariant?.author,
              icon: <User className="size-4" />,
            },
            ...(selectedVariant?.description
              ? [
                  {
                    label: "Description",
                    text: selectedVariant.description,
                    icon: <Map className="size-4" />,
                  },
                ]
              : []),
            ...(selectedVariant?.rules
              ? [
                  {
                    label: "Rules",
                    text: selectedVariant.rules,
                    icon: <BookOpen className="size-4" />,
                  },
                ]
              : []),
          ]}
        />
      ) : null}
    </div>
  );
};

const BOT_KIND_OPTIONS = [
  {
    value: GameBotKindEnum.none,
    label: "No bots",
    description: "Every nation is played by a human",
  },
  {
    value: GameBotKindEnum.basic,
    label: "Basic bots",
    description: "Open seats can be filled with bots that play simple orders",
  },
] as const;

const rankedBlockedReasonFor = (
  isPrivate: boolean,
  variant: Variant | undefined
) => {
  if (isPrivate) return "Private games can't be ranked";
  if (!variant?.ranked) return "Not available for this variant yet";
  return null;
};

function getBrowserTimezone(): string {
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const validTimezones = TIMEZONE_OPTIONS.map(
    o => o.value
  ) as readonly string[];
  return validTimezones.includes(tz) ? tz : "America/New_York";
}

const STEPS = ["General", "Deadlines", "Advanced"] as const;

const STEP_FIELDS: Record<number, (keyof GameFormValues)[]> = {
  0: [
    "name",
    "variantId",
    "mode",
    "private",
    "anonymous",
    "committedOnly",
    "ranked",
    "gameMaster",
    "botKind",
  ],
  1: [
    "deadlineMode",
    "movementPhaseDuration",
    "retreatPhaseDuration",
    "fixedDeadlineTime",
    "fixedDeadlineTimezone",
    "movementFrequency",
    "retreatFrequency",
  ],
  2: ["nmrExtensionsAllowed"],
};

interface StepperStep {
  label: string;
  disabled?: boolean;
}

interface StepperProps {
  steps: readonly StepperStep[];
  currentStep: number;
}

const Stepper: React.FC<StepperProps> = ({ steps, currentStep }) => (
  <div className="flex items-center">
    {steps.map((step, index) => {
      const isComplete = !step.disabled && index < currentStep;
      const isCurrent = !step.disabled && index === currentStep;
      return (
        <React.Fragment key={step.label}>
          <div
            className={cn(
              "flex items-center gap-2",
              step.disabled && "opacity-50"
            )}
          >
            <div
              className={cn(
                "flex size-7 items-center justify-center rounded-full border text-sm font-medium",
                isComplete &&
                  "border-primary bg-primary text-primary-foreground",
                isCurrent && "border-primary text-primary",
                !isComplete &&
                  !isCurrent &&
                  "border-muted-foreground/30 text-muted-foreground"
              )}
            >
              {isComplete ? <Check className="size-4" /> : index + 1}
            </div>
            <span
              className={cn(
                "text-sm font-medium",
                isCurrent ? "text-foreground" : "text-muted-foreground"
              )}
            >
              {step.label}
            </span>
          </div>
          {index < steps.length - 1 && (
            <div
              className={cn(
                "mx-3 h-px flex-1",
                index < currentStep ? "bg-primary" : "bg-border"
              )}
            />
          )}
        </React.Fragment>
      );
    })}
  </div>
);

interface CreateGameFormProps {
  onStandardSubmit: (data: GameFormValues) => Promise<void>;
  onSandboxSubmit: (data: GameFormValues) => Promise<void>;
  isSubmitting: boolean;
  variants: Variant[];
  initialVariantId?: string;
  initialPrivate?: boolean;
  initialMode?: GameMode;
  canCreateCommittedGame: boolean;
}

const CreateGameForm: React.FC<CreateGameFormProps> = ({
  onStandardSubmit,
  onSandboxSubmit,
  isSubmitting,
  variants,
  initialVariantId,
  initialPrivate,
  initialMode,
  canCreateCommittedGame,
}) => {
  const officialVariants = variants.filter(v => v.official);
  const communityVariants = variants.filter(v => !v.official);

  const defaultVariantId =
    initialVariantId ?? officialVariants[0]?.id ?? variants[0]?.id ?? "";
  const defaultVariant = variants.find(v => v.id === defaultVariantId);
  const initialCategory: VariantCategory =
    defaultVariant && !defaultVariant.official ? "community" : "official";

  const form = useForm<GameFormValues>({
    resolver: zodResolver(gameSchema),
    defaultValues: {
      name: randomGameName(),
      variantId: defaultVariantId,
      mode: initialMode ?? "standard",
      private: initialPrivate ?? false,
      anonymous: false,
      gameMaster: false,
      deadlineMode: "fixed_time",
      movementPhaseDuration: "24 hours",
      retreatPhaseDuration: null,
      fixedDeadlineTime: "21:00",
      fixedDeadlineTimezone: getBrowserTimezone(),
      movementFrequency: "daily",
      retreatFrequency: null,
      nmrExtensionsAllowed: "0",
      committedOnly: false,
      ranked: true,
      botKind: GameBotKindEnum.none,
    },
  });

  const [step, setStep] = useState(0);
  const [variantCategory, setVariantCategory] =
    useState<VariantCategory>(initialCategory);
  const [lastSelectedByCategory, setLastSelectedByCategory] = useState<
    Partial<Record<VariantCategory, string>>
  >({ [initialCategory]: defaultVariantId });

  const handleVariantCategoryChange = (category: VariantCategory) => {
    const currentVariantId = form.getValues("variantId");
    const targetVariants =
      category === "official" ? officialVariants : communityVariants;
    const savedId = lastSelectedByCategory[category];
    const newVariantId = savedId ?? targetVariants[0]?.id ?? "";
    // flushSync: Radix hidden <select> resets to "" if the new <option> isn't mounted yet.
    flushSync(() => {
      setLastSelectedByCategory(prev => ({
        ...prev,
        [variantCategory]: currentVariantId,
      }));
      setVariantCategory(category);
    });
    form.setValue("variantId", newVariantId, { shouldValidate: false });
  };

  const activeVariants =
    variantCategory === "official" ? officialVariants : communityVariants;

  const selectedVariant = variants?.find(v => v.id === form.watch("variantId"));
  const deadlineMode = form.watch("deadlineMode");
  const isPrivate = form.watch("private");
  const durationOptions = isPrivate
    ? [...PRIVATE_ONLY_DURATION_OPTIONS, ...DURATION_OPTIONS]
    : DURATION_OPTIONS;
  const isSandbox = form.watch("mode") === "sandbox";
  const rankedBlockedReason = rankedBlockedReasonFor(
    isPrivate,
    selectedVariant
  );
  const lastStep = isSandbox ? 0 : STEPS.length - 1;
  const isInitialVariantDraft =
    initialVariantId !== undefined &&
    variants.find(v => v.id === initialVariantId)?.status === "draft";

  const stepperSteps: StepperStep[] = STEPS.map((label, index) => ({
    label,
    disabled: isSandbox && index > 0,
  }));

  const handleNext = async () => {
    const valid = await form.trigger(STEP_FIELDS[step]);
    if (valid) {
      setStep(s => Math.min(s + 1, lastStep));
    }
  };

  const handleBack = () => setStep(s => Math.max(s - 1, 0));

  const handleFormSubmit = form.handleSubmit(async data => {
    if (step < lastStep) {
      await handleNext();
      return;
    }
    if (data.mode === "sandbox") {
      await onSandboxSubmit(data);
    } else {
      await onStandardSubmit(data);
    }
  });

  return (
    <Form {...form}>
      <form onSubmit={handleFormSubmit} className="space-y-6">
        <Stepper steps={stepperSteps} currentStep={step} />

        {step === 0 && (
          <div className="space-y-4">
            <h2 className="text-lg font-semibold">General</h2>

            <FormField
              control={form.control}
              name="mode"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>Mode</FormLabel>
                  <Select
                    onValueChange={value => {
                      field.onChange(value);
                      if (value === "sandbox") {
                        form.setValue("private", false);
                        form.setValue("gameMaster", false);
                      }
                    }}
                    value={field.value}
                    disabled={isSubmitting}
                  >
                    <FormControl>
                      <SelectTrigger>
                        <SelectValue />
                      </SelectTrigger>
                    </FormControl>
                    <SelectContent>
                      <SelectItem value="standard">Standard</SelectItem>
                      <SelectItem value="gunboat">Gunboat</SelectItem>
                      <SelectItem value="sandbox">Sandbox</SelectItem>
                    </SelectContent>
                  </Select>
                  <FormDescription>
                    {field.value === "gunboat" &&
                      "Player names are anonymized and messaging is disabled"}
                    {field.value === "sandbox" &&
                      "Practice by controlling all nations. No time limits—resolve when ready."}
                    {field.value === "standard" && "Standard play"}
                  </FormDescription>
                  <FormMessage />
                </FormItem>
              )}
            />

            <FormField
              control={form.control}
              name="name"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>Game Name</FormLabel>
                  <FormControl>
                    <Input {...field} disabled={isSubmitting} />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />

            <FormField
              control={form.control}
              name="private"
              render={({ field }) => (
                <FormItem className="flex flex-row items-start space-x-3 space-y-0">
                  <FormControl>
                    <Checkbox
                      checked={field.value}
                      onCheckedChange={checked => {
                        field.onChange(checked);
                        if (!checked) {
                          form.setValue("gameMaster", false);
                          if (
                            PRIVATE_ONLY_DURATION_VALUES.has(
                              form.getValues("movementPhaseDuration") ?? ""
                            )
                          ) {
                            form.setValue("movementPhaseDuration", "24 hours");
                          }
                          if (
                            PRIVATE_ONLY_DURATION_VALUES.has(
                              form.getValues("retreatPhaseDuration") ?? ""
                            )
                          ) {
                            form.setValue("retreatPhaseDuration", null);
                          }
                        }
                      }}
                      disabled={
                        isSubmitting || isInitialVariantDraft || isSandbox
                      }
                    />
                  </FormControl>
                  <div className="space-y-1 leading-none">
                    <FormLabel>Private</FormLabel>
                    <FormDescription>
                      Make this game private (only accessible via direct link,
                      not shown in public listings)
                    </FormDescription>
                  </div>
                </FormItem>
              )}
            />

            {form.watch("mode") === "standard" && (
              <FormField
                control={form.control}
                name="anonymous"
                render={({ field }) => (
                  <FormItem className="flex flex-row items-start space-x-3 space-y-0">
                    <FormControl>
                      <Checkbox
                        checked={field.value}
                        onCheckedChange={field.onChange}
                        disabled={isSubmitting}
                      />
                    </FormControl>
                    <div className="space-y-1 leading-none">
                      <FormLabel>Anonymous</FormLabel>
                      <FormDescription>
                        Player names are hidden until the game ends
                      </FormDescription>
                    </div>
                  </FormItem>
                )}
              />
            )}

            <FormField
              control={form.control}
              name="committedOnly"
              render={({ field }) => (
                <FormItem className="flex flex-row items-start space-x-3 space-y-0">
                  <FormControl>
                    <Checkbox
                      checked={field.value}
                      onCheckedChange={field.onChange}
                      disabled={
                        isSubmitting || isSandbox || !canCreateCommittedGame
                      }
                    />
                  </FormControl>
                  <div className="space-y-1 leading-none">
                    <FormLabel>Committed game</FormLabel>
                    <FormDescription>
                      Only players with a commitment of 10 or more can join
                    </FormDescription>
                  </div>
                </FormItem>
              )}
            />

            {!isSandbox && (
              <FormField
                control={form.control}
                name="ranked"
                render={({ field }) => (
                  <FormItem className="flex flex-row items-start space-x-3 space-y-0">
                    <FormControl>
                      <Checkbox
                        checked={field.value && !rankedBlockedReason}
                        onCheckedChange={field.onChange}
                        disabled={isSubmitting || !!rankedBlockedReason}
                      />
                    </FormControl>
                    <div className="space-y-1 leading-none">
                      <FormLabel>Ranked</FormLabel>
                      <FormDescription>
                        {rankedBlockedReason ??
                          "The result changes each player's rating"}
                      </FormDescription>
                    </div>
                  </FormItem>
                )}
              />
            )}

            <FormField
              control={form.control}
              name="gameMaster"
              render={({ field }) => (
                <FormItem className="flex flex-row items-start space-x-3 space-y-0">
                  <FormControl>
                    <Checkbox
                      checked={field.value}
                      onCheckedChange={field.onChange}
                      disabled={isSubmitting || !isPrivate || isSandbox}
                    />
                  </FormControl>
                  <div className="space-y-1 leading-none">
                    <FormLabel>Game Master</FormLabel>
                    <FormDescription>
                      Run this game as a non-playing Game Master. You won't take
                      a nation, but you can pause the game, extend deadlines,
                      and remove players. Only available in private games.
                    </FormDescription>
                  </div>
                </FormItem>
              )}
            />

            {!isSandbox && (
              <FormField
                control={form.control}
                name="botKind"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>Allow bots</FormLabel>
                    <FormControl>
                      <RadioGroup
                        value={field.value}
                        onValueChange={field.onChange}
                        disabled={isSubmitting}
                      >
                        {BOT_KIND_OPTIONS.map(option => (
                          <label
                            key={option.value}
                            className="flex cursor-pointer items-start gap-3"
                          >
                            <RadioGroupItem value={option.value} />
                            <span className="space-y-1 leading-none">
                              <span className="block text-sm font-medium">
                                {option.label}
                              </span>
                              <span className="block text-sm text-muted-foreground">
                                {option.description}
                              </span>
                            </span>
                          </label>
                        ))}
                      </RadioGroup>
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />
            )}

            <hr className="border-t" />

            <VariantSelector
              control={form.control}
              name="variantId"
              disabled={isSubmitting || isInitialVariantDraft}
              category={variantCategory}
              onCategoryChange={handleVariantCategoryChange}
              variants={activeVariants}
              selectedVariant={selectedVariant}
            />
          </div>
        )}

        {step === 1 && (
          <div className="space-y-4">
            <h2 className="text-lg font-semibold">Deadlines</h2>

            <FormField
              control={form.control}
              name="deadlineMode"
              render={({ field }) => (
                <FormItem>
                  <Tabs
                    value={field.value}
                    onValueChange={field.onChange}
                    className="w-full"
                  >
                    <TabsList className="w-full">
                      <TabsTrigger value="fixed_time" className="flex-1">
                        Fixed Time
                      </TabsTrigger>
                      <TabsTrigger value="duration" className="flex-1">
                        Duration
                      </TabsTrigger>
                    </TabsList>

                    <TabsContent value="duration" className="space-y-4 pt-4">
                      <div className="grid w-full grid-cols-2 gap-4">
                        <FormField
                          control={form.control}
                          name="movementPhaseDuration"
                          render={({ field: durationField }) => (
                            <FormItem>
                              <FormLabel>Movement</FormLabel>
                              <Select
                                onValueChange={durationField.onChange}
                                value={durationField.value}
                                disabled={isSubmitting}
                              >
                                <FormControl>
                                  <SelectTrigger className="w-full">
                                    <SelectValue />
                                  </SelectTrigger>
                                </FormControl>
                                <SelectContent>
                                  {durationOptions.map(option => (
                                    <SelectItem
                                      key={option.value}
                                      value={option.value}
                                    >
                                      {option.label}
                                    </SelectItem>
                                  ))}
                                </SelectContent>
                              </Select>
                              <FormMessage />
                            </FormItem>
                          )}
                        />

                        <FormField
                          control={form.control}
                          name="retreatPhaseDuration"
                          render={({ field: retreatField }) => (
                            <FormItem>
                              <FormLabel>Retreat/Adjustment</FormLabel>
                              <Select
                                onValueChange={retreatField.onChange}
                                value={retreatField.value ?? undefined}
                                disabled={isSubmitting}
                              >
                                <FormControl>
                                  <SelectTrigger className="w-full min-w-0 [&>[data-slot=select-value]]:min-w-0">
                                    <SelectValue placeholder="Same as movement" />
                                  </SelectTrigger>
                                </FormControl>
                                <SelectContent>
                                  {durationOptions.map(option => (
                                    <SelectItem
                                      key={option.value}
                                      value={option.value}
                                    >
                                      {option.label}
                                    </SelectItem>
                                  ))}
                                </SelectContent>
                              </Select>
                              <FormMessage />
                            </FormItem>
                          )}
                        />
                      </div>
                    </TabsContent>

                    <TabsContent value="fixed_time" className="space-y-4 pt-4">
                      <div className="grid w-full grid-cols-2 gap-4">
                        <FormField
                          control={form.control}
                          name="fixedDeadlineTime"
                          render={({ field: timeField }) => (
                            <FormItem>
                              <FormLabel>Time</FormLabel>
                              <FormControl>
                                <Input
                                  type="time"
                                  className="appearance-none"
                                  value={timeField.value ?? ""}
                                  onChange={timeField.onChange}
                                  disabled={isSubmitting}
                                />
                              </FormControl>
                              <FormMessage />
                            </FormItem>
                          )}
                        />

                        <FormField
                          control={form.control}
                          name="fixedDeadlineTimezone"
                          render={({ field: tzField }) => (
                            <FormItem>
                              <FormLabel>Timezone</FormLabel>
                              <Select
                                onValueChange={tzField.onChange}
                                value={tzField.value ?? undefined}
                                disabled={isSubmitting}
                              >
                                <FormControl>
                                  <SelectTrigger className="w-full">
                                    <SelectValue placeholder="Select" />
                                  </SelectTrigger>
                                </FormControl>
                                <SelectContent>
                                  {TIMEZONE_OPTIONS.map(option => (
                                    <SelectItem
                                      key={option.value}
                                      value={option.value}
                                    >
                                      {option.label}
                                    </SelectItem>
                                  ))}
                                </SelectContent>
                              </Select>
                              <FormMessage />
                            </FormItem>
                          )}
                        />
                      </div>

                      <div className="grid w-full grid-cols-2 gap-4">
                        <FormField
                          control={form.control}
                          name="movementFrequency"
                          render={({ field: freqField }) => (
                            <FormItem>
                              <FormLabel>Movement</FormLabel>
                              <Select
                                onValueChange={freqField.onChange}
                                value={freqField.value ?? undefined}
                                disabled={isSubmitting}
                              >
                                <FormControl>
                                  <SelectTrigger className="w-full">
                                    <SelectValue />
                                  </SelectTrigger>
                                </FormControl>
                                <SelectContent>
                                  {FREQUENCY_OPTIONS.map(option => (
                                    <SelectItem
                                      key={option.value}
                                      value={option.value}
                                    >
                                      {option.label}
                                    </SelectItem>
                                  ))}
                                </SelectContent>
                              </Select>
                              <FormMessage />
                            </FormItem>
                          )}
                        />

                        <FormField
                          control={form.control}
                          name="retreatFrequency"
                          render={({ field: retreatFreqField }) => (
                            <FormItem>
                              <FormLabel>Retreat/Adjustment</FormLabel>
                              <Select
                                onValueChange={retreatFreqField.onChange}
                                value={retreatFreqField.value ?? undefined}
                                disabled={isSubmitting}
                              >
                                <FormControl>
                                  <SelectTrigger className="w-full min-w-0 [&>[data-slot=select-value]]:min-w-0">
                                    <SelectValue placeholder="Same as movement" />
                                  </SelectTrigger>
                                </FormControl>
                                <SelectContent>
                                  {FREQUENCY_OPTIONS.map(option => (
                                    <SelectItem
                                      key={option.value}
                                      value={option.value}
                                    >
                                      {option.label}
                                    </SelectItem>
                                  ))}
                                </SelectContent>
                              </Select>
                              <FormMessage />
                            </FormItem>
                          )}
                        />
                      </div>
                    </TabsContent>
                  </Tabs>
                </FormItem>
              )}
            />

            <Alert className="mt-4">
              <Clock className="h-4 w-4" />
              <AlertDescription>
                <DeadlineSummary
                  game={{
                    movementPhaseDuration:
                      form.watch("movementPhaseDuration") ?? null,
                    retreatPhaseDuration:
                      form.watch("retreatPhaseDuration") ?? null,
                    deadlineMode,
                    fixedDeadlineTime: form.watch("fixedDeadlineTime") ?? null,
                    fixedDeadlineTimezone:
                      form.watch("fixedDeadlineTimezone") ?? null,
                    movementFrequency: form.watch("movementFrequency") ?? null,
                    retreatFrequency: form.watch("retreatFrequency") ?? null,
                  }}
                />
              </AlertDescription>
            </Alert>
          </div>
        )}

        {step === 2 && (
          <div className="space-y-4">
            <h2 className="text-lg font-semibold">Advanced</h2>

            <FormField
              control={form.control}
              name="nmrExtensionsAllowed"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>Automatic Extensions</FormLabel>
                  <Select
                    onValueChange={field.onChange}
                    value={field.value}
                    disabled={isSubmitting}
                  >
                    <FormControl>
                      <SelectTrigger>
                        <SelectValue />
                      </SelectTrigger>
                    </FormControl>
                    <SelectContent>
                      {NMR_EXTENSION_OPTIONS.map(option => (
                        <SelectItem key={option.value} value={option.value}>
                          {option.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <FormDescription>
                    Automatic extensions when players miss the deadline
                  </FormDescription>
                  <FormMessage />
                </FormItem>
              )}
            />
          </div>
        )}

        <ScreenFooter>
          {step > 0 && (
            <SecondaryButton
              type="button"
              onClick={handleBack}
              disabled={isSubmitting}
              className="flex-1"
            >
              <ArrowLeft />
              Back
            </SecondaryButton>
          )}
          {step < lastStep ? (
            <PrimaryButton
              key="next"
              type="button"
              onClick={handleNext}
              className="flex-1"
            >
              Next
              <ArrowRight />
            </PrimaryButton>
          ) : (
            <PrimaryButton
              key="submit"
              type="button"
              onClick={() => handleFormSubmit()}
              className="flex-1"
              disabled={isSubmitting}
            >
              {isSubmitting ? "Creating..." : "Create Game"}
            </PrimaryButton>
          )}
        </ScreenFooter>
      </form>
    </Form>
  );
};

const CreateGame: React.FC = () => {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const { data: allVariants } = useVariantsListSuspense();
  const { data: userProfile } = useUserRetrieveSuspense();

  const initialVariantId =
    searchParams.get(CREATE_GAME_PARAM.variantId) ?? undefined;
  const initialPrivate = searchParams.get(CREATE_GAME_PARAM.private) === "true";
  const initialMode: GameMode =
    searchParams.get("sandbox") === "true" ? "sandbox" : "standard";

  const initialVariantFromCatalogue = initialVariantId
    ? allVariants.find(v => v.id === initialVariantId)
    : undefined;
  const { data: fetchedInitialVariant } = useVariantsRetrieve(
    initialVariantId ?? "",
    { query: { enabled: !!initialVariantId && !initialVariantFromCatalogue } }
  );
  const initialVariant = initialVariantFromCatalogue ?? fetchedInitialVariant;
  const variants = React.useMemo(() => {
    if (initialVariant && !allVariants.some(v => v.id === initialVariant.id)) {
      return [initialVariant, ...allVariants];
    }
    return allVariants;
  }, [allVariants, initialVariant]);
  const createGameMutation = useGameCreate();
  const createSandboxGameMutation = useSandboxGameCreate();
  const checkNotificationPermission = useCheckNotificationPermission();

  const [similarMatch, setSimilarMatch] = useState<GameList | null>(null);
  const [pendingFormData, setPendingFormData] = useState<GameFormValues | null>(
    null
  );

  const submitCreateGame = async (data: GameFormValues) => {
    try {
      const formattedTime = data.fixedDeadlineTime
        ? `${data.fixedDeadlineTime}:00`
        : null;

      const game = await createGameMutation.mutateAsync({
        data: {
          name: data.name,
          variantId: data.variantId,
          private: data.private,
          gameMaster: data.gameMaster,
          ...modeToBackendFields(
            data.mode === "gunboat" ? "gunboat" : "standard",
            data.anonymous
          ),
          deadlineMode: data.deadlineMode,
          movementPhaseDuration:
            data.deadlineMode === "duration"
              ? data.movementPhaseDuration
              : undefined,
          retreatPhaseDuration:
            data.deadlineMode === "duration"
              ? data.retreatPhaseDuration
              : undefined,
          fixedDeadlineTime:
            data.deadlineMode === "fixed_time" ? formattedTime : null,
          fixedDeadlineTimezone:
            data.deadlineMode === "fixed_time"
              ? data.fixedDeadlineTimezone
              : null,
          movementFrequency:
            data.deadlineMode === "fixed_time" ? data.movementFrequency : null,
          retreatFrequency:
            data.deadlineMode === "fixed_time" ? data.retreatFrequency : null,
          nmrExtensionsAllowed: parseInt(data.nmrExtensionsAllowed, 10),
          commitmentRequirement: data.committedOnly ? "committed" : "open",
          botKind: data.botKind,
          ranked:
            data.ranked &&
            !rankedBlockedReasonFor(
              data.private,
              variants.find(v => v.id === data.variantId)
            ),
        },
      });
      toast.success("Game created successfully");
      checkNotificationPermission();
      navigate(`/game-info/${game.id}`);
    } catch {
      toast.error("Failed to create game");
    }
  };

  const handleStandardGameSubmit = async (data: GameFormValues) => {
    const skipSimilarCheck =
      data.private ||
      data.deadlineMode !== "duration" ||
      !data.movementPhaseDuration;

    if (!skipSimilarCheck) {
      try {
        const result = await queryClient.fetchQuery(
          getGamesFindSimilarRetrieveQueryOptions({
            variant: data.variantId,
            movement_phase_duration: data.movementPhaseDuration as string,
          })
        );
        if (result.game) {
          setSimilarMatch(result.game);
          setPendingFormData(data);
          return;
        }
      } catch {
        // Fall through to create on lookup failure — don't block the user.
      }
    }

    await submitCreateGame(data);
  };

  const handleSimilarMatchContinue = async () => {
    const data = pendingFormData;
    setSimilarMatch(null);
    setPendingFormData(null);
    if (data) {
      await submitCreateGame(data);
    }
  };

  const handleSimilarMatchJoin = () => {
    if (similarMatch) {
      navigate(`/game-info/${similarMatch.id}`);
    }
    setSimilarMatch(null);
    setPendingFormData(null);
  };

  const handleSandboxGameSubmit = async (data: GameFormValues) => {
    try {
      const game = await createSandboxGameMutation.mutateAsync({
        data: { name: data.name, variantId: data.variantId },
      });
      toast.success("Sandbox game created successfully");
      navigate(`/game/${game.id}`);
    } catch {
      toast.error("Failed to create sandbox game");
    }
  };

  const matchedVariant = similarMatch
    ? variants.find(v => v.id === similarMatch.variantId)
    : null;

  return (
    <div className="space-y-4">
      <ScreenCard>
        <ScreenCardContent>
          <CreateGameForm
            onStandardSubmit={handleStandardGameSubmit}
            onSandboxSubmit={handleSandboxGameSubmit}
            isSubmitting={
              createGameMutation.isPending ||
              createSandboxGameMutation.isPending
            }
            variants={variants}
            initialVariantId={initialVariantId}
            initialPrivate={initialPrivate}
            initialMode={initialMode}
            canCreateCommittedGame={userProfile.canCreateCommittedGame}
          />
        </ScreenCardContent>
      </ScreenCard>

      <AlertDialog
        open={similarMatch !== null}
        onOpenChange={open => {
          if (!open) {
            setSimilarMatch(null);
            setPendingFormData(null);
          }
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              A similar game is already forming
            </AlertDialogTitle>
            <AlertDialogDescription>
              Join it instead to start playing sooner.
            </AlertDialogDescription>
          </AlertDialogHeader>
          {similarMatch && (
            <div className="space-y-1 text-sm">
              <p className="font-semibold">{similarMatch.name}</p>
              <p className="text-muted-foreground">
                {similarMatch.members.length}
                {matchedVariant
                  ? ` / ${countPlayableNations(matchedVariant.nations)}`
                  : ""}{" "}
                players
              </p>
            </div>
          )}
          <AlertDialogFooter>
            <AlertDialogCancel onClick={handleSimilarMatchContinue}>
              Continue
            </AlertDialogCancel>
            <AlertDialogAction onClick={handleSimilarMatchJoin}>
              Join Them?
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
};

const CreateGameSuspense: React.FC = () => {
  return (
    <ScreenContainer>
      <ScreenHeader title="Create Game" />
      <QueryErrorBoundary>
        <Suspense fallback={<div></div>}>
          <CreateGame />
        </Suspense>
      </QueryErrorBoundary>
    </ScreenContainer>
  );
};

export { CreateGameSuspense as CreateGame, modeToBackendFields };
export type { CreateGameFormProps };
