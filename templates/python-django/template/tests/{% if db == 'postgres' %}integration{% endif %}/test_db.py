"""Against a real database (Testcontainers): the healthy path the default lane cannot reach."""

import pytest
from django.test import Client

pytestmark = [pytest.mark.integration, pytest.mark.django_db]


def test_health_is_200_against_a_real_database():
    response = Client().get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "services": {"database": "up"}}
