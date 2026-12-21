import React, { Suspense } from "react";
import { useLocation, useNavigate, Link } from "react-router";
import { cn } from "@/lib/utils";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
} from "@/components/ui/sidebar";
import { Item, ItemMedia, ItemContent, ItemTitle } from "@/components/ui/item";
import { DiplicityLogo } from "@/components/DiplicityLogo";
import { Navigation } from "@/components/Navigation";
import { SidebarUserArea } from "@/components/SidebarUserArea";
import { SafeAreaView } from "@/components/SafeAreaView";
import { ScreenFooterProvider } from "@/components/ScreenFooter";
import { OfflineBanner } from "@/components/OfflineBanner";
import { useUserRetrieveSuspense } from "@/api/generated/endpoints";
import { useIsMobile } from "@/hooks/use-mobile";
import {
  Home,
  Search,
  PlusCircle,
  MessageCircle,
  CircleHelp,
  ShieldAlert,
} from "lucide-react";

const navigationItems = [
  { label: "My Games", icon: Home, path: "/" },
  { label: "Find Games", icon: Search, path: "/find-games" },
  { label: "Create Game", icon: PlusCircle, path: "/create-game" },
  { label: "Community", icon: MessageCircle, path: "/community" },
];

const ModerationSidebarItem: React.FC = () => {
  const isMobile = useIsMobile();
  const { pathname } = useLocation();
  const { data: userProfile } = useUserRetrieveSuspense();

  if (isMobile || !userProfile.isModerator) {
    return null;
  }

  return (
    <SidebarMenuItem>
      <SidebarMenuButton
        asChild
        tooltip="Moderation"
        isActive={pathname.startsWith("/moderation")}
      >
        <Link to="/moderation">
          <ShieldAlert />
          <span>Moderation</span>
        </Link>
      </SidebarMenuButton>
    </SidebarMenuItem>
  );
};

interface HomeLayoutProps {
  /**
   * Main content area
   **/
  children: React.ReactNode;
  /**
   * Custom className for the root container
   **/
  className?: string;
}

/**
 * HomeLayout - A responsive app shell component
 *
 * Provides a three-column layout with navigation (left), main content (center),
 * and info panel (right), plus bottom navigation for mobile.
 * Uses ShadCN Sidebar for the left sidebar with collapsible functionality.
 *
 * Responsive behavior:
 * - Mobile: Sidebar hidden (trigger button shown) + center + bottom nav
 * - Tablet/Desktop: Collapsible sidebar (icon mode) + center + right (desktop only)
 *
 * @example
 * ```tsx
 * <HomeLayout>
 *   <MyGamesContent />
 * </HomeLayout>
 * ```
 */
const HomeLayout: React.FC<HomeLayoutProps> = ({ children, className }) => {
  const navigate = useNavigate();
  const location = useLocation();

  const navItems = navigationItems.map(item => ({
    ...item,
    isActive: location.pathname === item.path,
  }));

  const bottomClasses = cn("border-t bg-background", "block md:hidden");

  return (
    <SidebarProvider>
      <SafeAreaView
        className={cn("flex flex-col h-dvh w-full overflow-hidden", className)}
      >
        <OfflineBanner />
        <div className="flex items-stretch flex-1 min-h-0 w-full">
          {/* Left Sidebar - ShadCN Sidebar with collapsible functionality */}
          <Sidebar collapsible="icon">
            <SidebarHeader className="px-3 pt-6">
              <Item className="border-0 px-2 py-0">
                <ItemMedia>
                  <DiplicityLogo />
                </ItemMedia>
                <ItemContent>
                  <ItemTitle>Diplicity</ItemTitle>
                </ItemContent>
              </Item>
            </SidebarHeader>
            <SidebarContent>
              <Navigation
                items={navItems}
                variant="sidebar"
                onItemClick={path => navigate(path)}
              />
            </SidebarContent>
            <SidebarFooter>
              <SidebarMenu>
                <Suspense fallback={null}>
                  <ModerationSidebarItem />
                </Suspense>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild tooltip="Learn how to play">
                    <Link to="/learn-to-play">
                      <CircleHelp />
                      <span>Learn how to play</span>
                    </Link>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
              <Suspense fallback={null}>
                <SidebarUserArea />
              </Suspense>
            </SidebarFooter>
          </Sidebar>

          {/* Main Content Area */}
          <SidebarInset className="flex min-w-0 flex-1 flex-col">
            <ScreenFooterProvider className="max-w-[672px]">
              {footer => (
                <>
                  {/* Center content - scrollable */}
                  <div className="@container flex-1 overflow-y-auto">
                    <div className="mx-auto w-full max-w-[672px] py-4 px-2">
                      {children}
                    </div>
                  </div>
                  {footer}
                </>
              )}
            </ScreenFooterProvider>
          </SidebarInset>
        </div>

        {/* Bottom Navigation */}
        <div className={bottomClasses}>
          <Navigation
            items={navItems}
            variant="bottom"
            onItemClick={path => navigate(path)}
          />
        </div>
      </SafeAreaView>
    </SidebarProvider>
  );
};

export { HomeLayout };
export type { HomeLayoutProps };
