import 'package:flutter/material.dart';

/// Frozen dark palette plus shared metrics.
class AppColors {
  const AppColors._();

  static const Color bg = Color(0xFF0F1115);
  static const Color surface = Color(0xFF171A21);
  static const Color surfaceAlt = Color(0xFF1F232C);
  static const Color accent = Color(0xFFFF6B35);
  static const Color accentAlt = Color(0xFF7C5CFF);
  static const Color textPrimary = Color(0xFFECEFF4);
  static const Color textMuted = Color(0xFF9AA4B2);
  static const Color danger = Color(0xFFE5484D);
  static const Color success = Color(0xFF30A46C);
  static const Color divider = Color(0xFF262B36);
  static const double coverAspectRatio = 2 / 3;
  static const double cardRadius = 12;

  /// Sweeping highlight used by the shimmer skeletons.
  static const LinearGradient shimmerGradient = LinearGradient(
    begin: Alignment.topLeft,
    end: Alignment.bottomRight,
    colors: <Color>[Color(0x00FFFFFF), Color(0x14FFFFFF), Color(0x00FFFFFF)],
    stops: <double>[0.1, 0.5, 0.9],
  );
}
