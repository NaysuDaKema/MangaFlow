import 'package:flutter/material.dart';

import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/widgets/title_card_tile.dart';

/// Адаптивная сетка обложек с бесконечной прокруткой.
///
/// Число колонок зависит от ширины: 2 / 3 / 4 / 6 / 7.
/// Когда [onLoadMore] передан и [isLoadingMore] истинно, под сеткой
/// показывается ряд скелетонов — так пользователь видит, что подгрузка идёт.
class TitleGrid extends StatelessWidget {
  const TitleGrid({
    super.key,
    required this.titles,
    required this.onTap,
    this.onLoadMore,
    this.isLoadingMore = false,
    this.padding,
    this.baseUrl,
  });

  final List<TitleCard> titles;
  final void Function(TitleCard title) onTap;
  final VoidCallback? onLoadMore;
  final bool isLoadingMore;
  final EdgeInsetsGeometry? padding;
  final String? baseUrl;

  static int columnsFor(double width) {
    if (width < 600) return 2;
    if (width < 900) return 3;
    if (width < 1200) return 4;
    if (width < 1600) return 6;
    return 7;
  }

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, constraints) {
        final columns = columnsFor(constraints.maxWidth);

        return CustomScrollView(
          slivers: [
            SliverPadding(
              padding: padding ?? const EdgeInsets.all(16),
              sliver: SliverGrid(
                gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
                  crossAxisCount: columns,
                  crossAxisSpacing: 12,
                  mainAxisSpacing: 16,
                  childAspectRatio: 0.52,
                ),
                delegate: SliverChildBuilderDelegate(
                  (context, index) {
                    if (index >= titles.length) {
                      return null;
                    }
                    final title = titles[index];
                    return TitleCardTile(
                      // Ключ нужен, чтобы сетка переиспользовала элементы при
                      // добавлении страниц и Hero-переходы не «прыгали».
                      key: ValueKey<String>(title.id),
                      title: title,
                      onTap: onTap,
                      baseUrl: baseUrl,
                    );
                  },
                  childCount: titles.length,
                  findChildIndexCallback: (key) {
                    final valueKey = key as ValueKey<String>;
                    final index = titles
                        .indexWhere((t) => t.id == valueKey.value);
                    return index < 0 ? null : index;
                  },
                ),
              ),
            ),
            if (isLoadingMore)
              const SliverToBoxAdapter(
                child: Padding(
                  padding: EdgeInsets.only(bottom: 24),
                  child: Center(
                    child: SizedBox(
                      width: 22,
                      height: 22,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    ),
                  ),
                ),
              ),
          ],
        );
      },
    );
  }
}
