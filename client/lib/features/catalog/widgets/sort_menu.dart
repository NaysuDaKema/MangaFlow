import 'package:flutter/material.dart';
import 'package:mangaflow/core/config/app_constants.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// Sort selector over [AppConstants.sorts].
class SortMenu extends StatelessWidget {
  const SortMenu({super.key, required this.value, required this.onChanged});

  final String value;
  final ValueChanged<String> onChanged;

  @override
  Widget build(BuildContext context) {
    final l = AppLocalizations.of(context)!;
    return PopupMenuButton<String>(
      tooltip: l.catalogSort,
      initialValue: value,
      onSelected: onChanged,
      icon: const Icon(Icons.sort),
      itemBuilder: (context) => <PopupMenuEntry<String>>[
        for (final sort in AppConstants.sorts)
          PopupMenuItem<String>(
            value: sort,
            child: Row(
              children: <Widget>[
                Icon(
                  sort == value ? Icons.check : null,
                  size: 18,
                ),
                const SizedBox(width: 8),
                Text(_label(l, sort)),
              ],
            ),
          ),
      ],
    );
  }

  String _label(AppLocalizations l, String sort) {
    switch (sort) {
      case 'popular':
        return l.catalogSortPopular;
      case 'latest':
        return l.catalogSortLatest;
      case 'rating':
        return l.catalogSortRating;
      case 'title':
        return l.catalogSortTitle;
      case 'chapters':
        return l.catalogSortChapters;
      default:
        return sort;
    }
  }
}
