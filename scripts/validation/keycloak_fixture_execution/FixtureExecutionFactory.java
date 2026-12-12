package org.veritas.rehearsal;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.UUID;

import jakarta.ws.rs.Consumes;
import jakarta.ws.rs.HeaderParam;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.PathParam;
import jakarta.ws.rs.core.MediaType;
import jakarta.ws.rs.core.Response;
import jakarta.ws.rs.ext.Provider;

import org.keycloak.connections.jpa.JpaConnectionProvider;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.KeycloakSessionFactory;
import org.keycloak.services.resource.RealmResourceProvider;
import org.keycloak.services.resource.RealmResourceProviderFactory;
import org.keycloak.Config;

/** Disposable, opt-in endpoint for the signed role-grant rehearsal. */
public final class FixtureExecutionFactory implements RealmResourceProviderFactory {
    @Override
    public String getId() {
        return "veritas-fixture-execution";
    }

    @Override
    public RealmResourceProvider create(KeycloakSession session) {
        return new RealmResourceProvider() {
            @Override
            public Object getResource() {
                return new FixtureExecutionResource(session);
            }

            @Override
            public void close() {}
        };
    }

    @Override
    public void init(Config.Scope config) {}

    @Override
    public void postInit(KeycloakSessionFactory factory) {}

    @Override
    public void close() {}

    @Provider
    public static final class FixtureExecutionResource {
        private static final int MAX_AUTHORIZATION_BYTES = 262_144;
        private final KeycloakSession session;

        public FixtureExecutionResource(KeycloakSession session) {
            this.session = session;
        }

        private static Response rejection(Response.Status status) {
            return Response.status(status)
                .type(MediaType.TEXT_PLAIN_TYPE)
                .entity(status.getReasonPhrase())
                .build();
        }

        @POST
        @Path("users/{userId}/roles/{roleId}")
        @Consumes(MediaType.APPLICATION_JSON)
        public Response grant(
            @HeaderParam("X-Veritas-Fixture-Token") String token,
            @PathParam("userId") UUID userId,
            @PathParam("roleId") UUID roleId,
            InputStream body
        ) throws IOException {
            var realm = session.getContext().getRealm();
            var secret = System.getenv("ETR07_FIXTURE_EXECUTION_TOKEN");
            if (secret == null || secret.length() < 64 || realm == null || !realm.getName().startsWith("etr07-")) {
                return rejection(Response.Status.NOT_FOUND);
            }
            if (token == null || !MessageDigest.isEqual(
                secret.getBytes(StandardCharsets.UTF_8), token.getBytes(StandardCharsets.UTF_8)
            )) {
                return rejection(Response.Status.FORBIDDEN);
            }

            byte[] artifact = body.readNBytes(MAX_AUTHORIZATION_BYTES + 1);
            if (artifact.length == 0 || artifact.length > MAX_AUTHORIZATION_BYTES) {
                return rejection(Response.Status.BAD_REQUEST);
            }

            var user = session.users().getUserById(realm, userId.toString());
            var role = session.roles().getRoleById(realm, roleId.toString());
            var client = realm.getClientByClientId("etr07-client");
            if (user == null || role == null || client == null || !role.isClientRole()
                || !role.getName().equals("etr07-role") || !role.getContainerId().equals(client.getId())) {
                return rejection(Response.Status.NOT_FOUND);
            }
            if (user.hasDirectRole(role)) {
                return rejection(Response.Status.CONFLICT);
            }

            var database = session.getProvider(JpaConnectionProvider.class).getEntityManager();
            database.createNativeQuery("SELECT set_config('veritas.fixture_native_authorization', ?1, true)")
                .setParameter(1, new String(artifact, StandardCharsets.UTF_8))
                .getSingleResult();
            user.grantRole(role);
            database.flush();
            return Response.noContent().build();
        }
    }
}
