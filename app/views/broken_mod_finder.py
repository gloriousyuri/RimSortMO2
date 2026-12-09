"""
Find the broken mod: a guided half-and-half search.

Each round enables only half of the suspect mods (plus everything outside
the chosen scope, Core/DLC, and any suspects the enabled mods depend on),
saves, and asks whether the problem is still there. The answers narrow the
suspects down until one mod is left. Cancel puts the original list back.

The narrowing itself lives in :class:`BisectState`, which has no Qt and is
tested on its own.
"""

from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.models.metadata.metadata_structure import AboutXmlMod, ModType


@dataclass
class BisectState:
    """
    Pure narrowing logic.

    :param suspects: Mods that may be broken, in load order.
    :param requires: For each mod, the suspects it needs enabled to load.
    """

    suspects: list[str]
    requires: dict[str, set[str]] = field(default_factory=dict)
    rounds: int = 0
    testing: list[str] = field(default_factory=list)

    def next_round(self) -> list[str]:
        """Pick the suspects to enable this round (half, plus what they need)."""
        # Mods others depend on go first, so they can be tested on their own
        # (a dependency needs nothing extra; a dependent drags its needs along)
        needed_by_others = {
            needed for mod in self.suspects for needed in self.requires.get(mod, set())
        }
        ordered = sorted(self.suspects, key=lambda m: m not in needed_by_others)
        half = ordered[: max(1, len(ordered) // 2)]
        enabled = set(half)
        stack = list(half)
        while stack:
            for needed in self.requires.get(stack.pop(), set()):
                if needed in self.suspects and needed not in enabled:
                    enabled.add(needed)
                    stack.append(needed)
        self.testing = [m for m in self.suspects if m in enabled]
        self.rounds += 1
        return self.testing

    def answer(self, still_broken: bool) -> None:
        """Narrow the suspects by the result of the round just tested."""
        tested = set(self.testing)
        if still_broken:
            self.suspects = [m for m in self.suspects if m in tested]
        else:
            self.suspects = [m for m in self.suspects if m not in tested]

    @property
    def stuck(self) -> bool:
        """True when a round would test every suspect (no progress possible)."""
        return len(self.suspects) > 1 and len(self.testing) == len(self.suspects)

    @property
    def done(self) -> bool:
        return len(self.suspects) <= 1


class BrokenModFinder(QDialog):
    """Small always-on-top window that walks through the rounds."""

    def __init__(
        self,
        parent: QWidget,
        main_content: Any,
        library: Any,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Find the broken mod"))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setMinimumWidth(460)
        self.main_content = main_content
        self.mods_panel = main_content.mods_panel
        self.library = library
        self.metadata_controller = self.mods_panel.metadata_controller
        aml = self.mods_panel.active_mods_list
        # Original state, restored on cancel or at the end
        self.original_active: list[str] = list(aml.paths)
        self.original_parked: dict[str, str | None] = dict(aml.parked_anchors)
        self.original_enabled: list[str] = aml.enabled_paths()
        self.state: BisectState | None = None
        self.scope_outside: list[str] = []

        layout = QVBoxLayout(self)
        self.text = QLabel()
        self.text.setWordWrap(True)
        layout.addWidget(self.text)
        self.scope = QComboBox()
        self.scope.addItem(self.tr("All active mods"), None)
        for name in library.separator_names():
            self.scope.addItem(self.tr("Separator: {name}").format(name=name), name)
        layout.addWidget(self.scope)
        buttons = QHBoxLayout()
        self.start_button = QPushButton(self.tr("Start"))
        self.run_button = QPushButton(self.tr("Run RimWorld"))
        self.broken_button = QPushButton(self.tr("Still broken"))
        self.works_button = QPushButton(self.tr("Works now"))
        self.disable_button = QPushButton(self.tr("Disable it and finish"))
        self.cancel_button = QPushButton(self.tr("Cancel and restore my list"))
        for button in (
            self.start_button,
            self.run_button,
            self.broken_button,
            self.works_button,
            self.disable_button,
        ):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        layout.addWidget(self.cancel_button)
        self.start_button.clicked.connect(self._start)
        self.run_button.clicked.connect(self.main_content._do_run_game)
        self.broken_button.clicked.connect(lambda: self._answer(True))
        self.works_button.clicked.connect(lambda: self._answer(False))
        self.disable_button.clicked.connect(self._disable_and_finish)
        self.cancel_button.clicked.connect(self._cancel)
        self._show_intro()

    # ------------------------------------------------------------------

    def _name(self, uuid: str) -> str:
        mod = self.metadata_controller.get_mod(uuid)
        return str(getattr(mod, "name", None) or uuid)

    def _set_buttons(self, *visible: QPushButton) -> None:
        for button in (
            self.start_button,
            self.run_button,
            self.broken_button,
            self.works_button,
            self.disable_button,
        ):
            button.setVisible(button in visible)

    def _show_intro(self) -> None:
        self.text.setText(
            self.tr(
                "This finds which mod causes a problem by switching half of the "
                "suspects off each round. Your current list is kept and put back "
                "at the end, or when you cancel.<br><br>"
                "Each round: press <b>Run RimWorld</b>, check the problem, close "
                "the game, then answer.<br><br>"
                "Search within:"
            )
        )
        self.scope.setVisible(True)
        self._set_buttons(self.start_button)

    def _requires(self, suspects: set[str]) -> dict[str, set[str]]:
        """Which suspects each enabled mod needs (by package id)."""
        by_package: dict[str, str] = {}
        for uuid in self.original_enabled:
            mod = self.metadata_controller.get_mod(uuid)
            if isinstance(mod, AboutXmlMod) and mod.package_id:
                by_package[str(mod.package_id).lower()] = uuid
        result: dict[str, set[str]] = {}
        for uuid in self.original_enabled:
            mod = self.metadata_controller.get_mod(uuid)
            rules = getattr(mod, "overall_rules", None)
            dependencies = getattr(rules, "dependencies", {}) if rules else {}
            needed = {
                by_package[str(dep).lower()]
                for dep in dependencies
                if str(dep).lower() in by_package
                and by_package[str(dep).lower()] in suspects
            }
            if needed:
                result[uuid] = needed
        return result

    def _start(self) -> None:
        separator = self.scope.currentData()
        enabled = [u for u in self.original_enabled]
        in_scope = (
            set(self.library.mods_in_separator(separator))
            if separator
            else set(enabled)
        )
        suspects = []
        for uuid in enabled:
            mod = self.metadata_controller.get_mod(uuid)
            if mod is not None and mod.mod_type == ModType.LUDEON:
                continue
            if uuid in in_scope:
                suspects.append(uuid)
        if len(suspects) < 2:
            self.text.setText(
                self.tr("There need to be at least 2 enabled mods to search in.")
            )
            return
        self.scope_outside = [u for u in enabled if u not in set(suspects)]
        self.state = BisectState(suspects, self._requires(set(suspects)))
        self.scope.setVisible(False)
        self._next_round()

    def _apply(self, enabled_suspects: list[str]) -> None:
        """Enable only the outside-of-scope mods plus the given suspects, then save."""
        keep = set(self.scope_outside) | set(enabled_suspects)
        active = [u for u in self.original_enabled if u in keep]
        inactive = [u for u in self.metadata_controller.mods_metadata if u not in keep]
        aml = self.mods_panel.active_mods_list
        aml.parked_uuids = set()
        aml.parked_anchors = {}
        self.mods_panel._parked_path = self.mods_panel._parked_file()
        self.main_content._insert_data_into_lists(active, inactive)
        self.main_content._do_save()

    def _next_round(self) -> None:
        state = self.state
        assert state is not None
        testing = state.next_round()
        if state.stuck:
            self._finish_stuck()
            return
        self._apply(testing)
        self.text.setText(
            self.tr(
                "<b>Round {round}</b>: {left} suspect(s) left, {on} of them switched "
                "on now (about {rounds} more round(s)).<br><br>"
                "Press <b>Run RimWorld</b>, check the problem, close the game, then "
                "answer."
            ).format(
                round=state.rounds,
                left=len(state.suspects),
                on=len(testing),
                rounds=max(0, len(state.suspects).bit_length() - 1),
            )
        )
        self._set_buttons(self.run_button, self.broken_button, self.works_button)

    def _answer(self, still_broken: bool) -> None:
        state = self.state
        if state is None:
            return
        state.answer(still_broken)
        if not state.suspects:
            self._restore()
            self.text.setText(
                self.tr(
                    "Every suspect was ruled out, so the problem is probably not "
                    "caused by one of them (maybe a mod outside the search, or two "
                    "mods together). Your list is restored."
                )
            )
            self._set_buttons()
            return
        if state.done:
            self.culprit = state.suspects[0]
            self._restore()
            self.text.setText(
                self.tr(
                    "Found it: <b>{name}</b>.<br><br>Your original list is back. "
                    "You can disable this mod now, or keep it and look at it later."
                ).format(name=self._name(self.culprit))
            )
            self._set_buttons(self.disable_button)
            self.cancel_button.setText(self.tr("Close"))
            return
        self._next_round()

    def _finish_stuck(self) -> None:
        state = self.state
        assert state is not None
        self._restore()
        names = ", ".join(self._name(u) for u in state.suspects[:10])
        self.text.setText(
            self.tr(
                "These mods depend on each other, so they can't be split any "
                "further: <b>{names}</b>. Your list is restored."
            ).format(names=names)
        )
        self._set_buttons()

    def _restore(self) -> None:
        """Put the original load order (and disabled-in-place mods) back."""
        aml = self.mods_panel.active_mods_list
        active = list(self.original_active)
        inactive = [
            u for u in self.metadata_controller.mods_metadata if u not in set(active)
        ]
        aml.parked_anchors = dict(self.original_parked)
        aml.parked_uuids = set(self.original_parked)
        self.mods_panel._parked_path = self.mods_panel._parked_file()
        self.main_content._insert_data_into_lists(
            [u for u in active if u not in self.original_parked], inactive
        )
        self.mods_panel.save_parked()
        self.main_content._do_save()
        self.state = None

    def _disable_and_finish(self) -> None:
        culprit = getattr(self, "culprit", None)
        if culprit:
            self.library.deactivate([culprit])
            self.main_content._do_save()
        self.accept()

    def _cancel(self) -> None:
        if self.state is not None:
            self._restore()
        self.reject()

    def closeEvent(self, event: Any) -> None:
        if self.state is not None:
            self._restore()
        super().closeEvent(event)


def open_broken_mod_finder(window: Any) -> None:
    finder = BrokenModFinder(
        window,
        window.main_content_panel,
        window.main_content_panel.mods_panel.library_panel,
    )
    finder.show()
    window._broken_mod_finder = finder
