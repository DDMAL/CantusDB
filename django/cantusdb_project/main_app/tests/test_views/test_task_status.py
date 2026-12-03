from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from main_app.tests.make_fakes import make_fake_user

ASYNC_RESULT = "main_app.views.api.AsyncResult"


class TaskStatusTest(TestCase):
    """Only logged-in users can read a background task's result."""

    url = reverse("get-task-status")

    def test_logged_out_visitors_get_nothing(self):
        with patch(ASYNC_RESULT) as async_result:
            response = self.client.get(self.url, {"taskID": "some-task"})
        self.assertEqual(response.status_code, 403)
        # the task's result isn't read, so it isn't used up either
        async_result.assert_not_called()

    def test_logged_in_users_get_the_result(self):
        self.client.force_login(make_fake_user())
        with patch(ASYNC_RESULT) as async_result:
            async_result.return_value.successful.return_value = True
            async_result.return_value.result = {"error_count": 0}
            response = self.client.get(self.url, {"taskID": "some-task"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"status": "SUCCESS", "result": {"error_count": 0}}
        )
