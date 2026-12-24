import 'package:flutter/material.dart';
import 'package:mangaflow/core/storage/settings_store.dart' show ThemePreference;
import 'package:mangaflow/core/theme/app_colors.dart';

/// Material 3 themes for MangaFlow.
///
/// Built without a [BuildContext], so this file must never reference
/// `AppLocalizations`; dark is the default.
class AppTheme {
  const AppTheme._();

  static ThemeData get dark => _build(Brightness.dark);

  static ThemeData get light => _build(Brightness.light);

  /// Resolves [pref] against the platform brightness (`system` follows the platform).
  static ThemeData of(ThemePreference pref, Brightness platformBrightness) {
    switch (pref) {
      case ThemePreference.dark:
        return dark;
      case ThemePreference.light:
        return light;
      case ThemePreference.system:
        return platformBrightness == Brightness.dark ? dark : light;
    }
  }

  // Light counterparts of the frozen dark palette in [AppColors].
  static const Color _lightBg = Color(0xFFF5F6F8);
  static const Color _lightSurface = Color(0xFFFFFFFF);
  static const Color _lightSurfaceAlt = Color(0xFFEDEFF3);
  static const Color _lightDivider = Color(0xFFDCE0E6);
  static const Color _lightText = Color(0xFF161A20);
  static const Color _lightTextMuted = Color(0xFF5B6472);
  static const Color _lightAccentAlt = Color(0xFF6A4CE0);

  static ThemeData _build(Brightness brightness) {
    final isDark = brightness == Brightness.dark;

    final Color background = isDark ? AppColors.bg : _lightBg;
    final Color surface = isDark ? AppColors.surface : _lightSurface;
    final Color surfaceAlt = isDark ? AppColors.surfaceAlt : _lightSurfaceAlt;
    final Color dividerColor = isDark ? AppColors.divider : _lightDivider;
    final Color onSurface = isDark ? AppColors.textPrimary : _lightText;
    final Color muted = isDark ? AppColors.textMuted : _lightTextMuted;

    final ColorScheme scheme = ColorScheme.fromSeed(
      seedColor: AppColors.accent,
      brightness: brightness,
    ).copyWith(
      primary: AppColors.accent,
      onPrimary: Colors.white,
      secondary: isDark ? AppColors.accentAlt : _lightAccentAlt,
      surface: surface,
      onSurface: onSurface,
      error: AppColors.danger,
      outline: dividerColor,
    );

    final ThemeData base = ThemeData(
      useMaterial3: true,
      brightness: brightness,
      colorScheme: scheme,
    );

    final TextTheme textTheme = base.textTheme
        .apply(bodyColor: onSurface, displayColor: onSurface)
        .copyWith(
          titleLarge: base.textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w600, color: onSurface),
          titleMedium: base.textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w600, color: onSurface),
          titleSmall: base.textTheme.titleSmall?.copyWith(fontWeight: FontWeight.w600, color: onSurface),
          labelLarge: base.textTheme.labelLarge?.copyWith(fontWeight: FontWeight.w600, color: onSurface),
          bodySmall: base.textTheme.bodySmall?.copyWith(color: muted),
        );

    return base.copyWith(
      scaffoldBackgroundColor: background,
      canvasColor: background,
      cardColor: surface,
      dividerColor: dividerColor,
      textTheme: textTheme,
      iconTheme: IconThemeData(color: onSurface, size: 22),
      dividerTheme: DividerThemeData(color: dividerColor, thickness: 1, space: 1),
      appBarTheme: AppBarTheme(
        backgroundColor: background,
        foregroundColor: onSurface,
        elevation: 0,
        scrolledUnderElevation: 0,
        centerTitle: false,
        surfaceTintColor: Colors.transparent,
        titleTextStyle: TextStyle(
          fontSize: 18,
          fontWeight: FontWeight.w600,
          color: onSurface,
        ),
      ),
      cardTheme: CardTheme(
        color: surface,
        surfaceTintColor: Colors.transparent,
        shadowColor: Colors.black.withOpacity(isDark ? 0.4 : 0.08),
        elevation: 0,
        margin: EdgeInsets.zero,
        clipBehavior: Clip.antiAlias,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(AppColors.cardRadius),
        ),
      ),
      chipTheme: ChipThemeData(
        backgroundColor: surfaceAlt,
        selectedColor: AppColors.accent.withOpacity(0.18),
        disabledColor: surfaceAlt.withOpacity(0.5),
        brightness: brightness,
        elevation: 0,
        pressElevation: 0,
        showCheckmark: true,
        checkmarkColor: AppColors.accent,
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
        labelStyle: TextStyle(fontSize: 13, fontWeight: FontWeight.w500, color: onSurface),
        secondaryLabelStyle: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: AppColors.accent),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(10),
          side: BorderSide.none,
        ),
      ),
      inputDecorationTheme: InputDecorationTheme(
        filled: true,
        fillColor: surfaceAlt,
        isDense: true,
        contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
        hintStyle: TextStyle(color: muted),
        labelStyle: TextStyle(color: muted),
        border: _inputBorder(dividerColor),
        enabledBorder: _inputBorder(dividerColor),
        focusedBorder: _inputBorder(AppColors.accent, width: 1.5),
        errorBorder: _inputBorder(AppColors.danger),
        focusedErrorBorder: _inputBorder(AppColors.danger, width: 1.5),
      ),
      filledButtonTheme: FilledButtonThemeData(
        style: FilledButton.styleFrom(
          backgroundColor: AppColors.accent,
          foregroundColor: Colors.white,
          disabledBackgroundColor: AppColors.accent.withOpacity(0.4),
          disabledForegroundColor: Colors.white70,
          elevation: 0,
          minimumSize: const Size(0, 44),
          padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 14),
          textStyle: const TextStyle(fontSize: 14, fontWeight: FontWeight.w600),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(AppColors.cardRadius),
          ),
        ),
      ),
      sliderTheme: SliderThemeData(
        activeTrackColor: AppColors.accent,
        inactiveTrackColor: surfaceAlt,
        thumbColor: AppColors.accent,
        overlayColor: AppColors.accent.withOpacity(0.16),
        valueIndicatorColor: AppColors.accent,
        trackHeight: 4,
      ),
      navigationBarTheme: NavigationBarThemeData(
        height: 64,
        backgroundColor: surface,
        elevation: 0,
        indicatorColor: AppColors.accent.withOpacity(0.18),
        indicatorShape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(AppColors.cardRadius)),
        labelBehavior: NavigationDestinationLabelBehavior.alwaysShow,
        labelTextStyle: WidgetStateProperty.resolveWith<TextStyle?>((states) {
          final selected = states.contains(WidgetState.selected);
          return TextStyle(
            fontSize: 12,
            fontWeight: selected ? FontWeight.w600 : FontWeight.w400,
            color: selected ? AppColors.accent : muted,
          );
        }),
        iconTheme: WidgetStateProperty.resolveWith<IconThemeData?>((states) {
          final selected = states.contains(WidgetState.selected);
          return IconThemeData(size: 24, color: selected ? AppColors.accent : muted);
        }),
      ),
      navigationRailTheme: NavigationRailThemeData(
        backgroundColor: surface,
        elevation: 0,
        indicatorColor: AppColors.accent.withOpacity(0.18),
        labelType: NavigationRailLabelType.all,
        selectedIconTheme: const IconThemeData(size: 24, color: AppColors.accent),
        unselectedIconTheme: IconThemeData(size: 24, color: muted),
        selectedLabelTextStyle: const TextStyle(
          fontSize: 12,
          fontWeight: FontWeight.w600,
          color: AppColors.accent,
        ),
        unselectedLabelTextStyle: TextStyle(
          fontSize: 12,
          fontWeight: FontWeight.w400,
          color: muted,
        ),
      ),
    );
  }

  static OutlineInputBorder _inputBorder(Color color, {double width = 1}) {
    return OutlineInputBorder(
      borderRadius: BorderRadius.circular(AppColors.cardRadius),
      borderSide: BorderSide(color: color, width: width),
    );
  }
}
