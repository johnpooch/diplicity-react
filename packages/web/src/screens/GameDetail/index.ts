import { lazyScreen } from "../../utils/lazyScreen";

export const GameDetail = {
  MapScreen: lazyScreen(() => import("./MapScreen"), "MapScreen"),
  OrdersScreen: lazyScreen(() => import("./OrdersScreen"), "OrdersScreen"),
  ChannelListScreen: lazyScreen(
    () => import("./ChannelListScreen"),
    "ChannelListScreen"
  ),
  ChannelCreateScreen: lazyScreen(
    () => import("./ChannelCreateScreen"),
    "ChannelCreateScreen"
  ),
  ChannelScreen: lazyScreen(() => import("./ChannelScreen"), "ChannelScreen"),
  ChannelRenameScreen: lazyScreen(
    () => import("./ChannelRenameScreen"),
    "ChannelRenameScreen"
  ),
  ChannelOptionsScreen: lazyScreen(
    () => import("./ChannelOptionsScreen"),
    "ChannelOptionsScreen"
  ),
  GameInfoScreen: lazyScreen(
    () => import("./GameInfoScreen"),
    "GameInfoScreen"
  ),
  VariantDetailsScreen: lazyScreen(
    () => import("./VariantDetailsScreen"),
    "VariantDetailsScreen"
  ),
  PlayerInfoScreen: lazyScreen(
    () => import("./PlayerInfoScreen"),
    "PlayerInfoScreen"
  ),
  ProposeDrawScreen: lazyScreen(
    () => import("./ProposeDrawScreen"),
    "ProposeDrawScreen"
  ),
  DrawProposalsScreen: lazyScreen(
    () => import("./DrawProposalsScreen"),
    "DrawProposalsScreen"
  ),
  PlayerProfileScreen: lazyScreen(
    () => import("./PlayerProfileScreen"),
    "PlayerProfileScreen"
  ),
  NationPreferenceScreen: lazyScreen(
    () => import("./NationPreferenceScreen"),
    "NationPreferenceScreen"
  ),
  MemberScreen: lazyScreen(() => import("./MemberScreen"), "MemberScreen"),
  ReportMemberScreen: lazyScreen(
    () => import("./ReportMemberScreen"),
    "ReportMemberScreen"
  ),
  ReplaceScreen: lazyScreen(() => import("./ReplaceScreen"), "ReplaceScreen"),
};
