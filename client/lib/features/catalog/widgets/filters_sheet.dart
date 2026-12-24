import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/features/catalog/catalog_controller.dart';
import 'package:mangaflow/features/catalog/widgets/filters_panel.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// Bottom sheet with the catalog filters, used by the compact (mobile) layout.
///
/// [state] is the snapshot the caller had when opening the sheet; the sheet
/// watches the provider itself so the chips follow every change immediately.
Future<void> showFiltersSheet(
  BuildContext context, {
  required CatalogState state,
  required CatalogController controller,
}) {
  return showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    builder: (sheetContext) {
      final l = AppLocalizations.of(sheetContext)!;
      return Consumer(
        builder: (context, ref, _) {
          final current = ref.watch(catalogControllerProvider);
          return DraggableScrollableSheet(
            expand: false,
            initialChildSize: 0.75,
            minChildSize: 0.4,
            maxChildSize: 0.95,
            builder: (context, _) => SafeArea(
              child: Column(
                children: <Widget>[
                  Padding(
                    padding: const EdgeInsets.fromLTRB(16, 12, 8, 12),
                    child: Row(
                      children: <Widget>[
                        Expanded(
                          child: Text(
                            l.catalogFilters,
                            style: Theme.of(context).textTheme.titleMedium,
                          ),
                        ),
                        IconButton(
                          tooltip: MaterialLocalizations.of(context)
                              .closeButtonTooltip,
                          icon: const Icon(Icons.close),
                          onPressed: () => Navigator.of(context).pop(),
                        ),
                      ],
                    ),
                  ),
                  const Divider(height: 1),
                  Expanded(
                    child: FiltersPanel(state: current, controller: controller),
                  ),
                ],
              ),
            ),
          );
        },
      );
    },
  );
}
