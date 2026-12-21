import unittest
from unittest.mock import patch
from factory import board


class BoardTests(unittest.TestCase):
    @patch("factory.lifecycle.project")
    @patch("factory.lifecycle.board_item")
    def test_future_issue(self, add, update):
        config = dict(project="p", options=dict(review="r", done="d"))
        node = dict(number=42, id="future", state="OPEN", status=dict(name="In review"),
                    projectItems=dict(nodes=[]))
        board.reconcile(node, config)
        add.assert_called_once_with({"node_id": "future"}, config)
        update.assert_called_once_with(None, {"node_id": "future"}, add.return_value, "review")
        item = dict(project=dict(id="p"), id="i", isArchived=False,
                    fieldValueByName=dict(optionId="r"))
        node["projectItems"]["nodes"].append(item)
        board.reconcile(node, config)
        node.update(state="CLOSED", stateReason="NOT_PLANNED")
        board.reconcile(node, config)
        update.assert_called_once()
        node.update(stateReason="COMPLETED")
        board.reconcile(node, config)
        self.assertEqual(update.call_args.args[-1], "done")
        add.assert_called_once()
