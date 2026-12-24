import 'package:flutter/material.dart';

import 'package:mangaflow/core/theme/app_colors.dart';

/// Бегущий блик. Используется вместо спиннеров во всех скелетонах.
///
/// Реализован без сторонних пакетов: `AnimationController` двигает
/// [LinearGradient] внутри [ShaderMask].
class Shimmer extends StatefulWidget {
  const Shimmer({super.key, required this.child, this.enabled = true});

  final Widget child;

  /// `false` — просто отрисовать [child] без анимации (полезно в тестах).
  final bool enabled;

  @override
  State<Shimmer> createState() => _ShimmerState();
}

class _ShimmerState extends State<Shimmer> with SingleTickerProviderStateMixin {
  late final AnimationController _controller = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 1400),
  );

  @override
  void initState() {
    super.initState();
    if (widget.enabled) {
      _controller.repeat();
    }
  }

  @override
  void didUpdateWidget(covariant Shimmer oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.enabled && !_controller.isAnimating) {
      _controller.repeat();
    } else if (!widget.enabled && _controller.isAnimating) {
      _controller.stop();
    }
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (!widget.enabled) {
      return widget.child;
    }

    return AnimatedBuilder(
      animation: _controller,
      child: widget.child,
      builder: (context, child) {
        return ShaderMask(
          blendMode: BlendMode.srcATop,
          shaderCallback: (bounds) {
            final dx = (_controller.value * 2 - 1) * bounds.width;
            return LinearGradient(
              colors: const [
                AppColors.surfaceAlt,
                Color(0xFF2B313D),
                AppColors.surfaceAlt,
              ],
              stops: const [0.35, 0.5, 0.65],
              begin: Alignment.centerLeft,
              end: Alignment.centerRight,
              transform: _SlideGradient(dx),
            ).createShader(bounds);
          },
          child: child,
        );
      },
    );
  }
}

/// Сдвигает градиент по горизонтали на [dx] пикселей.
class _SlideGradient extends GradientTransform {
  const _SlideGradient(this.dx);

  final double dx;

  @override
  Matrix4 transform(Rect bounds, {TextDirection? textDirection}) {
    return Matrix4.translationValues(dx, 0, 0);
  }
}

/// Прямоугольник-заглушка под будущий контент.
class SkeletonBox extends StatelessWidget {
  const SkeletonBox({
    super.key,
    this.width,
    this.height,
    this.radius = 8,
  });

  final double? width;
  final double? height;
  final double radius;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: width,
      height: height,
      decoration: BoxDecoration(
        color: AppColors.surfaceAlt,
        borderRadius: BorderRadius.circular(radius),
      ),
    );
  }
}

/// Скелетон сетки обложек — показывается до первой загрузки каталога.
class TitleGridSkeleton extends StatelessWidget {
  const TitleGridSkeleton({super.key, this.count = 12, this.padding});

  final int count;
  final EdgeInsetsGeometry? padding;

  @override
  Widget build(BuildContext context) {
    final width = MediaQuery.sizeOf(context).width;
    final columns = width < 600
        ? 2
        : width < 900
            ? 3
            : width < 1200
                ? 4
                : width < 1600
                    ? 6
                    : 7;

    return Shimmer(
      child: GridView.builder(
        padding: padding ?? const EdgeInsets.all(16),
        physics: const NeverScrollableScrollPhysics(),
        itemCount: count,
        gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
          crossAxisCount: columns,
          crossAxisSpacing: 12,
          mainAxisSpacing: 16,
          childAspectRatio: 0.52,
        ),
        itemBuilder: (context, index) => Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: const [
            Expanded(child: SkeletonBox(radius: AppColors.cardRadius)),
            SizedBox(height: 8),
            SkeletonBox(height: 12, width: 110),
            SizedBox(height: 6),
            SkeletonBox(height: 10, width: 70),
          ],
        ),
      ),
    );
  }
}

/// Скелетон вертикального списка (история, главы, источники).
class ListSkeleton extends StatelessWidget {
  const ListSkeleton({super.key, this.count = 6, this.itemHeight = 96});

  final int count;
  final double itemHeight;

  @override
  Widget build(BuildContext context) {
    return Shimmer(
      child: ListView.separated(
        padding: const EdgeInsets.all(16),
        physics: const NeverScrollableScrollPhysics(),
        itemCount: count,
        separatorBuilder: (_, __) => const SizedBox(height: 12),
        itemBuilder: (context, index) => SizedBox(
          height: itemHeight,
          child: Row(
            children: const [
              SkeletonBox(width: 64, height: 96, radius: 8),
              SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    SkeletonBox(height: 14, width: 200),
                    SizedBox(height: 8),
                    SkeletonBox(height: 11, width: 120),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
