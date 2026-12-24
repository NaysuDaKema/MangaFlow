import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// Navigation chrome for the shell branches: a rail on desktop, a bottom
/// navigation bar on mobile.
///
/// v2 adds the `/updates` branch (with the unread badge) to both, and exposes
/// the secondary screens from the desktop rail as well, so every new screen is
/// one tap away without a keyboard.
class AppShell extends ConsumerStatefulWidget {
  const AppShell({super.key, required this.navigationShell});

  final StatefulNavigationShell navigationShell;

  @override
  ConsumerState<AppShell> createState() => _AppShellState();
}

class _AppShellState extends ConsumerState<AppShell> {
  void _onDestinationSelected(int index) {
    if (index >= _branchCount) {
      // Secondary screens live outside the shell's branches.
      final extra = _secondaryRoutes[index - _branchCount];
      context.go(extra.route);
      return;
    }
    widget.navigationShell.goBranch(
      index,
      initialLocation: index == widget.navigationShell.currentIndex,
    );
  }

  /// Number of [StatefulShellBranch]es, in router order.
  static const int _branchCount = 6;

  /// Root-level v2 screens, shown on the desktop rail after the branches.
  static const List<({String route, IconData icon, IconData selectedIcon})>
      _secondaryRoutes = <({String route, IconData icon, IconData selectedIcon})>[
    (
      route: AppRoutes.subscriptions,
      icon: Icons.bookmark_outline,
      selectedIcon: Icons.bookmark,
    ),
    (
      route: AppRoutes.plugins,
      icon: Icons.extension_outlined,
      selectedIcon: Icons.extension,
    ),
    (
      route: AppRoutes.sync,
      icon: Icons.sync_outlined,
      selectedIcon: Icons.sync,
    ),
    (
      route: AppRoutes.cbz,
      icon: Icons.archive_outlined,
      selectedIcon: Icons.archive,
    ),
  ];

  @override
  Widget build(BuildContext context) {
    final t = AppLocalizations.of(context);
    final badge = ref.watch(updateBadgeProvider);
    final selectedIndex = widget.navigationShell.currentIndex;
    final destinations = <_ShellDestination>[
      _ShellDestination(
        icon: Icons.home_outlined,
        selectedIcon: Icons.home,
        label: t.navHome,
      ),
      _ShellDestination(
        icon: Icons.explore_outlined,
        selectedIcon: Icons.explore,
        label: t.navCatalog,
      ),
      _ShellDestination(
        icon: Icons.collections_bookmark_outlined,
        selectedIcon: Icons.collections_bookmark,
        label: t.navLibrary,
      ),
      _ShellDestination(
        icon: Icons.notifications_none,
        selectedIcon: Icons.notifications,
        label: t.navUpdates,
        badgeCount: badge,
      ),
      _ShellDestination(
        icon: Icons.cloud_download_outlined,
        selectedIcon: Icons.cloud_download,
        label: t.navSources,
      ),
      _ShellDestination(
        icon: Icons.settings_outlined,
        selectedIcon: Icons.settings,
        label: t.navSettings,
      ),
    ];

    return LayoutBuilder(
      builder: (context, constraints) {
        if (constraints.maxWidth >= AppConfig.desktopBreakpoint) {
          return Scaffold(
            body: Row(
              children: <Widget>[
                NavigationRail(
                  extended: true,
                  selectedIndex: selectedIndex,
                  onDestinationSelected: _onDestinationSelected,
                  leading: Padding(
                    padding: const EdgeInsets.fromLTRB(12, 16, 12, 8),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: <Widget>[
                        const Icon(
                          Icons.auto_stories,
                          color: AppColors.accent,
                        ),
                        const SizedBox(width: 8),
                        Text(
                          AppConfig.appName,
                          style: Theme.of(context)
                              .textTheme
                              .titleMedium
                              ?.copyWith(fontWeight: FontWeight.w600),
                        ),
                      ],
                    ),
                  ),
                  destinations: <NavigationRailDestination>[
                    for (final destination in destinations)
                      NavigationRailDestination(
                        icon: _badgedIcon(destination, destination.icon),
                        selectedIcon:
                            _badgedIcon(destination, destination.selectedIcon),
                        label: Text(destination.label),
                      ),
                    for (final route in _secondaryRoutes)
                      NavigationRailDestination(
                        icon: Icon(route.icon),
                        selectedIcon: Icon(route.selectedIcon),
                        label: Text(_secondaryLabel(t, route.route)),
                      ),
                  ],
                ),
                const VerticalDivider(width: 1),
                Expanded(child: widget.navigationShell),
              ],
            ),
          );
        }

        return Scaffold(
          body: widget.navigationShell,
          bottomNavigationBar: NavigationBar(
            selectedIndex: selectedIndex,
            onDestinationSelected: _onDestinationSelected,
            destinations: <NavigationDestination>[
              for (final destination in destinations)
                NavigationDestination(
                  icon: _badgedIcon(destination, destination.icon),
                  selectedIcon:
                      _badgedIcon(destination, destination.selectedIcon),
                  label: destination.label,
                  tooltip: destination.label,
                ),
            ],
          ),
        );
      },
    );
  }

  /// Wraps the icon in a [Badge] when the destination carries a counter.
  ///
  /// The badge is shown in both the selected and the unselected state: the point
  /// is to be visible while the user is somewhere else.
  Widget _badgedIcon(_ShellDestination destination, IconData icon) {
    final child = Icon(icon);
    if (destination.badgeCount <= 0) return child;
    return Badge(
      label: Text('${destination.badgeCount}'),
      child: child,
    );
  }

  String _secondaryLabel(AppLocalizations t, String route) {
    switch (route) {
      case AppRoutes.subscriptions:
        return t.subscriptionsTitle;
      case AppRoutes.plugins:
        return t.pluginsTitle;
      case AppRoutes.sync:
        return t.syncTitle;
      case AppRoutes.cbz:
        return t.cbzTitle;
      default:
        return route;
    }
  }
}

class _ShellDestination {
  const _ShellDestination({
    required this.icon,
    required this.selectedIcon,
    required this.label,
    this.badgeCount = 0,
  });

  final IconData icon;
  final IconData selectedIcon;
  final String label;
  final int badgeCount;
}
