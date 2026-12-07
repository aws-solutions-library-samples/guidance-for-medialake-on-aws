"""Layout validation tests — size bounds, unknown types, config caps,
widget/dashboard caps, and the dashboard-count limit.

Pure-Python tests over ``validate_layout`` / ``check_dashboard_limit``.
"""

from __future__ import annotations

from domain.models import DashboardLayouts, LayoutItem, WidgetConfig
from domain.services import (
    ERROR_CODE_INVALID_LAYOUT,
    ERROR_CODE_MAX_DASHBOARDS_EXCEEDED,
    ERROR_CODE_MAX_WIDGETS_EXCEEDED,
    MAX_DASHBOARDS,
    MAX_WIDGETS,
    WIDGET_CONSTRAINTS,
    check_dashboard_limit,
    validate_layout,
)


def _widget(widget_id="w-1", widget_type="favorites", config=None) -> WidgetConfig:
    return WidgetConfig(id=widget_id, type=widget_type, config=config or {})


def _item(i="w-1", x=0, y=0, w=6, h=4) -> LayoutItem:
    return LayoutItem(i=i, x=x, y=y, w=w, h=h)


class TestValidLayouts:
    def test_valid_dashboard_passes(self):
        widgets = [_widget()]
        layouts = DashboardLayouts(lg=[_item(w=6, h=4)])
        result = validate_layout(widgets, layouts)
        assert result.valid is True
        assert result.errors == []
        assert result.error_code is None

    def test_empty_dashboard_passes(self):
        result = validate_layout([], DashboardLayouts())
        assert result.valid is True

    def test_boundary_sizes_pass(self):
        """min and max bounds are inclusive."""
        constraint = WIDGET_CONSTRAINTS["favorites"]
        widgets = [_widget("w-min"), _widget("w-max")]
        layouts = DashboardLayouts(
            lg=[
                _item("w-min", w=constraint.min_w, h=constraint.min_h),
                _item("w-max", w=constraint.max_w, h=constraint.max_h),
            ]
        )
        result = validate_layout(widgets, layouts)
        assert result.valid is True

    def test_layout_item_for_unknown_widget_id_is_ignored(self):
        """Layout entries whose id matches no widget are skipped (no crash)."""
        widgets = [_widget("w-1")]
        layouts = DashboardLayouts(lg=[_item("w-1"), _item("orphan", w=1, h=1)])
        result = validate_layout(widgets, layouts)
        assert result.valid is True


class TestSizeBounds:
    def test_width_below_min_fails(self):
        constraint = WIDGET_CONSTRAINTS["favorites"]
        widgets = [_widget()]
        layouts = DashboardLayouts(lg=[_item(w=constraint.min_w - 1, h=4)])
        result = validate_layout(widgets, layouts)
        assert result.valid is False
        assert result.error_code == ERROR_CODE_INVALID_LAYOUT
        assert any("w" in e.field for e in result.errors)

    def test_width_above_max_fails(self):
        constraint = WIDGET_CONSTRAINTS["favorites"]
        widgets = [_widget()]
        layouts = DashboardLayouts(lg=[_item(w=constraint.max_w + 1, h=4)])
        result = validate_layout(widgets, layouts)
        assert result.valid is False
        assert result.error_code == ERROR_CODE_INVALID_LAYOUT

    def test_height_out_of_bounds_fails(self):
        constraint = WIDGET_CONSTRAINTS["workflow-status"]
        widgets = [_widget(widget_type="workflow-status")]
        layouts = DashboardLayouts(lg=[_item(w=6, h=constraint.max_h + 1)])
        result = validate_layout(widgets, layouts)
        assert result.valid is False
        assert result.error_code == ERROR_CODE_INVALID_LAYOUT
        assert any(".h" in e.field for e in result.errors)

    def test_bounds_checked_across_all_breakpoints(self):
        """A violation on md or sm is caught, not just lg."""
        widgets = [_widget()]
        layouts = DashboardLayouts(
            lg=[_item(w=6, h=4)],
            md=[_item(w=6, h=4)],
            sm=[_item(w=1, h=1)],  # below favorites min 3x2
        )
        result = validate_layout(widgets, layouts)
        assert result.valid is False
        assert any(e.field.startswith("layouts.sm.") for e in result.errors)

    def test_narrow_sm_breakpoint_allows_full_width_stack(self):
        """B1 regression: on the 1-column ``sm`` breakpoint a widget stacks
        full-width at w=1, which is below every widget's 12-col ``min_w``.
        Width bounds live in the 12-col space and must NOT be enforced on a
        breakpoint narrower than ``min_w`` — otherwise every newly-added
        widget is rejected with "Width 1 is outside bounds [3, 12]". Height
        bounds still apply (h=4 here is valid for favorites)."""
        widgets = [_widget(widget_type="favorites")]
        layouts = DashboardLayouts(
            lg=[_item(w=6, h=4)],
            md=[_item(w=6, h=4)],
            sm=[_item(w=1, h=4)],  # full-width stack on 1-col sm; height valid
        )
        result = validate_layout(widgets, layouts)
        assert result.valid is True
        assert result.errors == []

    def test_narrow_sm_breakpoint_still_enforces_height(self):
        """The ``sm`` width skip must not disable height checks: a widget
        that stacks full-width (w=1) but is too short (h below min) is still
        rejected on ``sm`` for its height only."""
        widgets = [_widget(widget_type="favorites")]
        layouts = DashboardLayouts(
            lg=[_item(w=6, h=4)],
            sm=[_item(w=1, h=1)],  # width ok on 1-col sm; height below min 2
        )
        result = validate_layout(widgets, layouts)
        assert result.valid is False
        assert any(e.field == "layouts.sm.w-1.h" for e in result.errors)
        # …but no width error should be reported on the narrow sm breakpoint.
        assert not any(e.field == "layouts.sm.w-1.w" for e in result.errors)

    def test_lg_width_violation_still_caught_when_sm_is_full_width(self):
        """The narrow-``sm`` skip is breakpoint-scoped: a genuine width
        violation on the 12-col ``lg`` breakpoint is still reported even when
        the same widget legitimately stacks to w=1 on ``sm``."""
        widgets = [_widget(widget_type="favorites")]
        layouts = DashboardLayouts(
            lg=[_item(w=1, h=4)],  # w=1 < favorites min_w=3 on 12-col lg → error
            sm=[_item(w=1, h=4)],  # same w=1 is fine on 1-col sm
        )
        result = validate_layout(widgets, layouts)
        assert result.valid is False
        assert any(e.field == "layouts.lg.w-1.w" for e in result.errors)
        assert not any(e.field.startswith("layouts.sm.") for e in result.errors)

    def test_multiple_violations_all_reported(self):
        widgets = [_widget("w-1"), _widget("w-2")]
        layouts = DashboardLayouts(lg=[_item("w-1", w=1, h=1), _item("w-2", w=99, h=99)])
        result = validate_layout(widgets, layouts)
        assert result.valid is False
        assert len(result.errors) >= 4  # w and h violations for both widgets


class TestUnknownType:
    def test_unknown_widget_type_fails(self):
        widgets = [_widget(widget_type="does-not-exist")]
        result = validate_layout(widgets, DashboardLayouts())
        assert result.valid is False
        assert result.error_code == ERROR_CODE_INVALID_LAYOUT
        assert any("type" in e.field for e in result.errors)
        assert any("does-not-exist" in e.message for e in result.errors)

    def test_injected_constraints_extend_known_types(self):
        """Constraints are injectable — a caller-supplied definition table
        makes otherwise-unknown types valid."""
        from domain.services import WidgetConstraint

        custom = {
            "custom-widget": WidgetConstraint(
                default_w=6, default_h=4, min_w=2, min_h=2, max_w=12, max_h=8
            )
        }
        widgets = [_widget(widget_type="custom-widget")]
        layouts = DashboardLayouts(lg=[_item(w=6, h=4)])
        result = validate_layout(widgets, layouts, constraints=custom)
        assert result.valid is True

        # And the built-in table no longer applies.
        result_builtin = validate_layout(
            [_widget(widget_type="favorites")], DashboardLayouts(), constraints=custom
        )
        assert result_builtin.valid is False


class TestConfigCaps:
    def test_widget_config_over_4kb_fails(self):
        big_config = {"data": "x" * 5000}
        widgets = [_widget(config=big_config)]
        result = validate_layout(widgets, DashboardLayouts())
        assert result.valid is False
        assert result.error_code == ERROR_CODE_INVALID_LAYOUT
        assert any("config" in e.field for e in result.errors)

    def test_widget_config_under_cap_passes(self):
        widgets = [_widget(config={"maxItems": 10, "showAssets": True})]
        layouts = DashboardLayouts(lg=[_item()])
        result = validate_layout(widgets, layouts)
        assert result.valid is True

    def test_total_dashboard_over_32kb_fails(self):
        """Many widgets each under the per-widget cap can still exceed the
        total dashboard cap."""
        widgets = [_widget(widget_id=f"w-{i}", config={"data": "x" * 3000}) for i in range(15)]
        result = validate_layout(widgets, DashboardLayouts())
        assert result.valid is False
        assert any(e.field == "dashboard" for e in result.errors)


class TestWidgetCap:
    def test_over_max_widgets_fails_with_dedicated_code(self):
        widgets = [_widget(widget_id=f"w-{i}") for i in range(MAX_WIDGETS + 1)]
        result = validate_layout(widgets, DashboardLayouts())
        assert result.valid is False
        assert result.error_code == ERROR_CODE_MAX_WIDGETS_EXCEEDED

    def test_exactly_max_widgets_passes(self):
        widgets = [_widget(widget_id=f"w-{i}") for i in range(MAX_WIDGETS)]
        result = validate_layout(widgets, DashboardLayouts())
        assert result.valid is True


class TestDashboardLimit:
    def test_under_limit_passes(self):
        assert check_dashboard_limit(0).valid is True
        assert check_dashboard_limit(MAX_DASHBOARDS - 1).valid is True

    def test_at_limit_fails(self):
        result = check_dashboard_limit(MAX_DASHBOARDS)
        assert result.valid is False
        assert result.error_code == ERROR_CODE_MAX_DASHBOARDS_EXCEEDED

    def test_over_limit_fails(self):
        assert check_dashboard_limit(MAX_DASHBOARDS + 5).valid is False
