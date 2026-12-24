import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/config/app_constants.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/features/catalog/catalog_controller.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// Side panel / bottom sheet body with every catalog filter.
///
/// Every interaction is applied immediately through
/// `controller.applyQuery(state.query.copyWith(...))`.
class FiltersPanel extends ConsumerWidget {
  const FiltersPanel({
    super.key,
    required this.state,
    required this.controller,
  });

  final CatalogState state;
  final CatalogController controller;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final l = AppLocalizations.of(context)!;
    final locale = Localizations.localeOf(context).languageCode;
    final query = state.query;

    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 24),
      children: <Widget>[
        _FilterGroup(
          title: l.catalogType,
          child: Wrap(
            spacing: 8,
            runSpacing: 8,
            children: <Widget>[
              for (final type in AppConstants.contentTypes)
                FilterChip(
                  label: Text(_typeLabel(l, type)),
                  selected: query.type == type,
                  onSelected: (selected) =>
                      _apply(query.copyWith(type: selected ? type : '')),
                ),
            ],
          ),
        ),
        _FilterGroup(
          title: l.catalogStatus,
          child: Wrap(
            spacing: 8,
            runSpacing: 8,
            children: <Widget>[
              for (final status in AppConstants.statuses)
                FilterChip(
                  label: Text(_statusLabel(l, status)),
                  selected: query.status == status,
                  onSelected: (selected) =>
                      _apply(query.copyWith(status: selected ? status : '')),
                ),
            ],
          ),
        ),
        _FilterGroup(
          title: '${l.catalogYearFrom} — ${l.catalogYearTo}',
          child: _YearRangeSlider(
            yearFrom: query.yearFrom,
            yearTo: query.yearTo,
            onChanged: (from, to) =>
                _apply(query.copyWith(yearFrom: from, yearTo: to)),
          ),
        ),
        _FilterGroup(
          title: l.catalogOriginalLanguage,
          child: Wrap(
            spacing: 8,
            runSpacing: 8,
            children: <Widget>[
              for (final language in AppConstants.originalLanguages)
                FilterChip(
                  label: Text(AppConstants.languageDisplayName(language)),
                  selected: query.originalLanguage == language,
                  onSelected: (selected) => _apply(
                    query.copyWith(
                      originalLanguage: selected ? language : '',
                    ),
                  ),
                ),
            ],
          ),
        ),
        if (state.genres.isNotEmpty)
          _FilterGroup(
            title: l.catalogGenres,
            child: Wrap(
              spacing: 8,
              runSpacing: 8,
              children: <Widget>[
                for (final genre in state.genres)
                  FilterChip(
                    label: Text(genre.label(locale)),
                    selected: query.genres.contains(genre.id),
                    onSelected: (selected) =>
                        _apply(query.copyWith(genres: _toggleGenre(genre.id, selected))),
                  ),
              ],
            ),
          ),
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton.icon(
            onPressed: controller.resetFilters,
            icon: const Icon(Icons.restart_alt),
            label: Text(l.catalogResetFilters),
          ),
        ),
      ],
    );
  }

  void _apply(CatalogQuery next) {
    // page 1 is enforced by CatalogController.applyQuery.
    controller.applyQuery(next.copyWith(page: 1));
  }

  List<String> _toggleGenre(String id, bool selected) {
    final next = List<String>.of(state.query.genres);
    if (selected) {
      if (!next.contains(id)) next.add(id);
    } else {
      next.remove(id);
    }
    return next;
  }

  String _typeLabel(AppLocalizations l, String type) {
    switch (type) {
      case 'manga':
        return l.catalogTypeManga;
      case 'manhwa':
        return l.catalogTypeManhwa;
      case 'manhua':
        return l.catalogTypeManhua;
      default:
        return type;
    }
  }

  String _statusLabel(AppLocalizations l, String status) {
    switch (status) {
      case 'ongoing':
        return l.catalogStatusOngoing;
      case 'completed':
        return l.catalogStatusCompleted;
      case 'hiatus':
        return l.catalogStatusHiatus;
      case 'dropped':
        return l.catalogStatusDropped;
      default:
        return l.catalogStatusUnknown;
    }
  }
}

class _FilterGroup extends StatelessWidget {
  const _FilterGroup({super.key, required this.title, required this.child});

  final String title;
  final Widget child;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Padding(
      padding: const EdgeInsets.only(bottom: 20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(
            title,
            style: theme.textTheme.titleSmall
                ?.copyWith(color: theme.colorScheme.onSurfaceVariant),
          ),
          const SizedBox(height: 8),
          child,
        ],
      ),
    );
  }
}

/// Year filter over [AppConstants.yearRange]; the full range means "any year".
class _YearRangeSlider extends StatefulWidget {
  const _YearRangeSlider({
    super.key,
    required this.yearFrom,
    required this.yearTo,
    required this.onChanged,
  });

  final int? yearFrom;
  final int? yearTo;
  final void Function(int from, int to) onChanged;

  @override
  State<_YearRangeSlider> createState() => _YearRangeSliderState();
}

class _YearRangeSliderState extends State<_YearRangeSlider> {
  static final int _minYear = AppConstants.yearRange.first;
  static final int _maxYear = AppConstants.yearRange.last;

  late RangeValues _values;

  @override
  void initState() {
    super.initState();
    // `widget` is only reachable from here, not from a field initialiser.
    _values = _resolve(widget.yearFrom, widget.yearTo);
  }

  @override
  void didUpdateWidget(covariant _YearRangeSlider oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.yearFrom != widget.yearFrom ||
        oldWidget.yearTo != widget.yearTo) {
      final next = _resolve(widget.yearFrom, widget.yearTo);
      if (next != _values) _values = next;
    }
  }

  RangeValues _resolve(int? from, int? to) {
    final start = (from ?? _minYear).clamp(_minYear, _maxYear).toDouble();
    final end = (to ?? _maxYear).clamp(_minYear, _maxYear).toDouble();
    return RangeValues(start, end < start ? start : end);
  }

  @override
  Widget build(BuildContext context) {
    final start = _values.start.round();
    final end = _values.end.round();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        Text(
          '$start — $end',
          textAlign: TextAlign.center,
          style: Theme.of(context).textTheme.labelLarge,
        ),
        RangeSlider(
          min: _minYear.toDouble(),
          max: _maxYear.toDouble(),
          divisions: _maxYear - _minYear,
          values: _values,
          labels: RangeLabels('$start', '$end'),
          onChanged: (values) => setState(() => _values = values),
          onChangeEnd: (values) =>
              widget.onChanged(values.start.round(), values.end.round()),
        ),
      ],
    );
  }
}
